"""Stage 08 tests: Telegram bot — webhook route, /start, chat reply bridge,
notifications.

No real Telegram traffic ever: the dispatcher's Bot is swapped for a stub
(Bot subclass with a mocked, never-connecting session and an overridden
send_message that records calls) via `dispatcher.set_bot` BEFORE any update
is fed, so `get_bot()` can never construct the real client. Redis access from
bot handlers is pointed at the fakeredis instance by patching the handlers'
module-level `get_redis`.
"""

import asyncio
import json
import time
import uuid
from itertools import count

import pytest
from aiogram.types import Update
from sqlalchemy import select

from app.bot import dispatcher
from app.models.chat import ChatMessage
from app.models.room import Participant, Room
from app.models.user import User
from app.services import chat_hub
from tests.test_chat import _drawn_pair
from tests.test_chat import ws_database as _ws_database  # noqa: F401 (fixture reuse)
from tests.test_rooms import _guest

WEBHOOK_SECRET = "test-webhook-secret"  # conftest env, set before app import
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
APP_PUBLIC_URL = "https://wenyro.com"


@pytest.fixture(scope="module", autouse=True)
async def _bot_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    import app.models  # noqa: F401
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture
def bot_redis(_app, fake_redis, monkeypatch) -> object:
    """Point every bot-side redis accessor (start, chat_bridge, webhook dedup)
    at the fakeredis instance."""
    import app.bot.webhook as webhook
    from app.bot.handlers import chat_bridge, start

    monkeypatch.setattr(chat_bridge, "get_redis", lambda: fake_redis)
    monkeypatch.setattr(start, "get_redis", lambda: fake_redis)
    monkeypatch.setattr(webhook, "get_redis", lambda: fake_redis)
    return fake_redis


def _tg_user(tg_id: int, username: str) -> dict:
    return {"id": tg_id, "is_bot": False, "first_name": "Test", "username": username}


def _message_dict(
    tg_id: int,
    username: str,
    text: str,
    *,
    reply_to_id: int | None = None,
    reply_text: str | None = None,
) -> dict:
    payload: dict = {
        "message_id": next(_message_dict.seq),
        "date": int(time.time()),
        "chat": {"id": tg_id, "type": "private"},
        "from": _tg_user(tg_id, username),
        "text": text,
    }
    if reply_to_id is not None:
        payload["reply_to_message"] = {
            "message_id": reply_to_id,
            "date": int(time.time()) - 60,
            "chat": {"id": tg_id, "type": "private"},
            "from": {"id": 42, "is_bot": True, "first_name": "Wenyro Bot"},
            "text": reply_text or "[От Тайного Санты] привет",
        }
    return payload


_message_dict.seq = count(1)


def _webhook_body(message: dict, update_id: int = 1) -> dict:
    return {"update_id": update_id, "message": message}


async def _feed(message: dict) -> None:
    update = Update.model_validate(_webhook_body(message))
    await dispatcher.feed_update(update)


async def _bind(db_session, participant_id: str, tg_id: int, username: str) -> None:
    user = (
        (
            await db_session.execute(
                select(User)
                .join(Participant, Participant.user_id == User.id)
                .where(Participant.id == uuid.UUID(participant_id))
            )
        )
        .scalars()
        .one()
    )
    user.telegram_id = tg_id
    user.telegram_username = username
    await db_session.commit()


# --- 1. Webhook route --------------------------------------------------------


async def test_webhook_route_registered(_app) -> None:
    paths = set(_app.openapi()["paths"].keys())
    assert "/tg-webhook" in paths


async def test_webhook_rejects_wrong_or_missing_secret(client) -> None:
    body = _webhook_body(_message_dict(7000, "someone", "hi"))
    async with client() as ac:
        missing = await ac.post("/tg-webhook", json=body)
        wrong = await ac.post(
            "/tg-webhook", json=body, headers={SECRET_HEADER: "nope"}
        )
    assert missing.status_code == 403
    assert wrong.status_code == 403


async def test_webhook_accepts_valid_update(client, bot_stub) -> None:
    # Plain non-reply text: the bridge ignores it, the route still answers 200.
    async with client() as ac:
        resp = await ac.post(
            "/tg-webhook",
            json=_webhook_body(_message_dict(7000, "someone", "just a text")),
            headers={SECRET_HEADER: WEBHOOK_SECRET},
        )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert bot_stub.sent == []


async def test_webhook_malformed_payload_400(client, bot_stub) -> None:
    async with client() as ac:
        resp = await ac.post(
            "/tg-webhook", json={"update_id": 1, "message": 42},
            headers={SECRET_HEADER: WEBHOOK_SECRET},
        )
    assert resp.status_code == 400


async def test_webhook_503_when_bot_token_empty(client, bot_stub, monkeypatch) -> None:
    """Settings reload trick: the route's module-level get_settings is
    replaced (get_settings is lru_cached, so a fresh env cannot help)."""
    from types import SimpleNamespace

    from pydantic import SecretStr

    stub_settings = SimpleNamespace(
        bot_token=SecretStr(""),
        bot_webhook_secret=SecretStr(WEBHOOK_SECRET),
        app_public_url=APP_PUBLIC_URL,
    )
    monkeypatch.setattr("app.bot.webhook.get_settings", lambda: stub_settings)
    async with client() as ac:
        resp = await ac.post(
            "/tg-webhook",
            json=_webhook_body(_message_dict(7000, "someone", "hi")),
            headers={SECRET_HEADER: WEBHOOK_SECRET},
        )
    assert resp.status_code == 503
    assert resp.json() == {"detail": "bot_disabled"}


# --- 1b. update_id dedup (redelivery protection) ------------------------------


async def test_webhook_dedup_duplicate_not_reprocessed(
    client, bot_redis, bot_stub
) -> None:
    """The same update_id twice: second delivery is 200 but a no-op."""
    body = _webhook_body(_message_dict(7000, "someone", "/start"), update_id=501)
    async with client() as ac:
        first = await ac.post(
            "/tg-webhook", json=body, headers={SECRET_HEADER: WEBHOOK_SECRET}
        )
        second = await ac.post(
            "/tg-webhook", json=body, headers={SECRET_HEADER: WEBHOOK_SECRET}
        )
    assert first.status_code == 200 and second.status_code == 200
    assert first.json() == {"ok": True} == second.json()
    assert len(bot_stub.sent) == 1  # greeting sent exactly once


async def test_webhook_dedup_distinct_updates_both_process(
    client, bot_redis, bot_stub
) -> None:
    async with client() as ac:
        for uid in (601, 602):
            resp = await ac.post(
                "/tg-webhook",
                json=_webhook_body(_message_dict(7000, "someone", "/start"), uid),
                headers={SECRET_HEADER: WEBHOOK_SECRET},
            )
            assert resp.status_code == 200
    assert len(bot_stub.sent) == 2


async def test_webhook_dedup_redis_down_fails_open(
    client, bot_stub, monkeypatch
) -> None:
    class _BrokenRedis:
        async def set(self, *a, **kw):
            raise ConnectionError("redis down")

    import app.bot.webhook as webhook

    monkeypatch.setattr(webhook, "get_redis", lambda: _BrokenRedis())
    async with client() as ac:
        resp = await ac.post(
            "/tg-webhook",
            json=_webhook_body(_message_dict(7000, "someone", "/start"), 701),
            headers={SECRET_HEADER: WEBHOOK_SECRET},
        )
    assert resp.status_code == 200
    assert len(bot_stub.sent) == 1  # fail-open: processed


async def test_webhook_dedup_bridged_reply_once_only(
    client, db_session, bot_redis, bot_stub
) -> None:
    """A redelivered reply update must not duplicate the chat row or publish
    twice (I-2 regression: Telegram redelivery of bridged replies)."""
    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.giver_pid, 8001, "santa_tg")
    await _bind(db_session, pair.receiver_pid, 8002, "giftee_tg")
    anchor = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="anchored",
        tg_message_id=801,
    )
    db_session.add(anchor)
    await db_session.commit()

    pubsub = bot_redis.pubsub()
    await pubsub.subscribe(chat_hub.channel(uuid.UUID(pair.thread_id)))
    assert await pubsub.get_message(timeout=5) is not None  # subscribe ack

    update = _webhook_body(
        _message_dict(8002, "giftee_tg", "единственный ответ", reply_to_id=801),
        update_id=901,
    )
    async with client() as ac:
        for _ in range(2):  # original delivery + Telegram redelivery
            resp = await ac.post(
                "/tg-webhook", json=update, headers={SECRET_HEADER: WEBHOOK_SECRET}
            )
            assert resp.status_code == 200

    rows = (
        (
            await db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.thread_id == uuid.UUID(pair.thread_id)
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2  # anchor + exactly ONE bridged reply
    assert len(bot_stub.sent) == 1  # one notification to the santa

    events: list[dict] = []
    deadline = time.monotonic() + 5
    while len(events) < 1 and time.monotonic() < deadline:
        event = await pubsub.get_message(timeout=1)
        if event and event["type"] == "message":
            events.append(event)
    assert len(events) == 1  # exactly one new_message published
    await pubsub.aclose()


# --- 2. /start ----------------------------------------------------------------


async def test_start_plain_greeting(bot_stub) -> None:
    await _feed(_message_dict(7001, "user1", "/start"))
    assert len(bot_stub.sent) == 1
    sent = bot_stub.sent[0]
    assert sent["chat_id"] == 7001
    assert "Wenyro" in sent["text"]
    assert sent.get("reply_markup") in (None,)


async def test_start_room_payload_shows_mini_app_button(bot_stub) -> None:
    code = "ABCD2345"  # 8 chars, valid alphabet
    await _feed(_message_dict(7001, "user1", f"/start r_{code}"))
    assert len(bot_stub.sent) == 1
    markup = bot_stub.sent[0]["reply_markup"]
    button = markup.inline_keyboard[0][0]
    assert button.text == "🎁 Открыть Wenyro"
    assert button.url == f"{APP_PUBLIC_URL}/r/{code}"


async def test_start_bad_room_code_greets_without_button(bot_stub) -> None:
    for bad in ("r_AB@D2345", "r_ABCD234", "r_ABCD2345X"):
        await _feed(_message_dict(7001, "user1", f"/start {bad}"))
    assert len(bot_stub.sent) == 3
    for sent in bot_stub.sent:
        assert sent.get("reply_markup") in (None,)


async def test_start_link_token_binds_account(
    client, db_session, bot_redis, bot_stub
) -> None:
    await _guest(client)  # ensure an unbound web user exists
    user = (
        await db_session.execute(select(User).where(User.telegram_id.is_(None)))
    ).scalars().first()
    assert user is not None
    user_id = user.id

    from app.core.security import create_link_token

    link_token = await create_link_token(bot_redis, user_id)
    await _feed(
        _message_dict(7100, "guest_tg", f"/start link_{link_token}")
    )
    assert len(bot_stub.sent) == 1
    assert "✅" in bot_stub.sent[0]["text"]

    await db_session.refresh(user)  # binding was committed by the handler's session
    assert user.telegram_id == 7100
    assert user.telegram_username == "guest_tg"

    # Token was consumed (one-shot): a second use fails politely.
    await _feed(_message_dict(7100, "guest_tg", f"/start link_{link_token}"))
    assert len(bot_stub.sent) == 2
    assert "✅" not in bot_stub.sent[1]["text"]
    assert user.telegram_id == 7100  # binding unchanged


async def test_start_link_token_conflict_for_foreign_user(
    client, db_session, bot_redis, bot_stub
) -> None:
    await _guest(client)  # ensure an unbound web user exists for the token
    from app.core.security import create_link_token

    link_token = await create_link_token(
        bot_redis,
        (
            await db_session.execute(select(User).where(User.telegram_id.is_(None)))
        )
        .scalars()
        .first()
        .id,
    )
    # tg 7101 is already bound to another user below.
    other = User(
        telegram_id=7101,
        telegram_username="other_tg",
        display_name="Other",
        avatar_url="",
    )
    db_session.add(other)
    await db_session.commit()
    await _feed(_message_dict(7101, "other_tg", f"/start link_{link_token}"))
    assert len(bot_stub.sent) == 1
    assert "уже привязан" in bot_stub.sent[0]["text"]


# --- 3/4. Chat reply bridge ---------------------------------------------------


async def test_bridge_reply_persists_publishes_and_notifies(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.giver_pid, 7201, "santa_tg")
    await _bind(db_session, pair.receiver_pid, 7202, "giftee_tg")

    # Santa's WS message was persisted earlier; the notification the GIFTEE
    # received carries tg message id 555 — the reply anchor.
    anchor = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="привет от санты",
        tg_message_id=555,
    )
    db_session.add(anchor)
    await db_session.commit()

    pubsub = bot_redis.pubsub()
    await pubsub.subscribe(chat_hub.channel(uuid.UUID(pair.thread_id)))
    assert await pubsub.get_message(timeout=5) is not None  # subscribe ack

    await _feed(
        _message_dict(7202, "giftee_tg", "привет, спасибо!", reply_to_id=555)
    )

    rows = (
        (
            await db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.thread_id == uuid.UUID(pair.thread_id)
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    reply = next(r for r in rows if r.id != anchor.id)
    assert reply.sender_role == "giftee"
    assert str(reply.sender_participant_id) == pair.receiver_pid
    assert reply.body == "привет, спасибо!"

    # Notification went to the counterpart (santa), with the giftee prefix.
    assert len(bot_stub.sent) == 1
    sent = bot_stub.sent[0]
    assert sent["chat_id"] == 7201
    assert sent["text"].startswith("[От подопечного ")
    assert "привет, спасибо!" in sent["text"]
    # The notification id became the new row's reply anchor.
    await db_session.refresh(reply)  # updated by notify's own session
    assert reply.tg_message_id == 1000

    event = await pubsub.get_message(timeout=5)
    assert event is not None and event["type"] == "message"
    data = event["data"] if isinstance(event["data"], str) else event["data"].decode()
    body = json.loads(data)
    assert body["type"] == "new_message"
    # Same per-recipient serialization as the WS path: identical on the WS side.
    # The REPLY was sent by the giftee: santa sees the real giftee card,
    # giftee's own socket view shows "me".
    giftee_name = (
        (
            await db_session.execute(
                select(User)
                .join(Participant, Participant.user_id == User.id)
                .where(Participant.id == uuid.UUID(pair.receiver_pid))
            )
        )
        .scalars()
        .one()
        .display_name
    )
    santa_view = body["views"]["santa"]
    assert santa_view["sender"] == {
        "participant_id": pair.receiver_pid,
        "display_name": giftee_name,
        "avatar_url": "",
    }
    assert santa_view["body"] == "привет, спасибо!"
    giftee_view = body["views"]["giftee"]
    assert giftee_view["sender"] == "me"
    assert giftee_view["body"] == "привет, спасибо!"
    assert set(giftee_view.keys()) == {
        "message_id",
        "sender",
        "body",
        "image_url",
        "read_at",
        "created_at",
    }
    await pubsub.aclose()


async def test_bridge_reply_from_non_member_ignored(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    # A room participant who is NOT part of this assignment's thread.
    room_id = (
        await db_session.execute(select(Room).where(Room.code == pair.code))
    ).scalar_one().id
    parts = (
        await db_session.execute(
            select(Participant).where(Participant.room_id == room_id)
        )
    ).scalars().all()
    outsider_pid = next(
        p.id for p in parts
        if str(p.id) not in (pair.giver_pid, pair.receiver_pid)
    )
    await _bind(db_session, str(outsider_pid), 7303, "third_tg")
    anchor = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="anchored",
        tg_message_id=777,
    )
    db_session.add(anchor)
    await db_session.commit()

    await _feed(_message_dict(7303, "third_tg", "я тоже отвечу", reply_to_id=777))
    assert bot_stub.sent == []
    count = len(
        (
            await db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.thread_id == uuid.UUID(pair.thread_id)
                )
            )
        )
        .scalars()
        .all()
    )
    assert count == 1  # only the anchor; no new row


async def test_bridge_reply_unknown_anchor_silent(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.receiver_pid, 7402, "giftee_tg")
    await _feed(_message_dict(7402, "giftee_tg", "ответ неизвестному", reply_to_id=999999))
    assert bot_stub.sent == []
    rows = (
        (
            await db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.thread_id == uuid.UUID(pair.thread_id)
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 0  # no row, no crash


async def test_bridge_reply_unbound_user_gets_hint(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    anchor = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="anchored",
        tg_message_id=556,
    )
    db_session.add(anchor)
    await db_session.commit()
    await _feed(_message_dict(7500, "unknown_tg", "привет", reply_to_id=556))
    assert len(bot_stub.sent) == 1
    assert "web" in bot_stub.sent[0]["text"].lower()
    rows = (
        (
            await db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.thread_id == uuid.UUID(pair.thread_id)
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1


# --- 5. Notification flow -----------------------------------------------------


async def test_notify_send_timeout_skips_and_continues(
    client, db_session, bot_redis, bot_stub, monkeypatch
) -> None:
    """I-1 regression: a hung Telegram send must not stall anything. The
    notify leg returns within the (patched) timeout, reports False and the
    chat message stays persisted with tg_message_id NULL."""
    from tests.conftest import StubBot as _StubBot

    class HangingBot(_StubBot):
        async def send_message(self, chat_id, text, **kwargs):
            await asyncio.Event().wait()  # hangs far beyond any timeout

    from app.bot.handlers import chat_bridge

    hanging = HangingBot()
    dispatcher.set_bot(hanging)
    monkeypatch.setattr(chat_bridge, "NOTIFY_TIMEOUT_SECONDS", 0.2)

    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.receiver_pid, 7902, "giftee_tg")
    message = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="пройдёт без уведомления",
    )
    db_session.add(message)
    await db_session.commit()

    started = time.monotonic()
    result = await chat_bridge.notify_chat_message(message.id)
    elapsed = time.monotonic() - started

    assert result is False
    assert elapsed < 5.0  # returned at the (patched) timeout, not hung
    assert hanging.sent == []
    row = await db_session.get(ChatMessage, message.id)
    assert row is not None  # chat message persisted
    assert row.tg_message_id is None  # anchor left NULL, flow untouched


async def test_notify_santa_message_prefix_and_anchor(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.receiver_pid, 7602, "giftee_tg")
    message = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="куплю твой подарок",
    )
    db_session.add(message)
    await db_session.commit()

    from app.bot.handlers import chat_bridge

    await chat_bridge.notify_chat_message(message.id)
    assert len(bot_stub.sent) == 1
    sent = bot_stub.sent[0]
    assert sent["chat_id"] == 7602
    assert sent["text"].startswith("[От Тайного Санты]")
    assert "куплю твой подарок" in sent["text"]
    row = await db_session.get(ChatMessage, message.id)
    await db_session.refresh(row)  # updated by notify's own session
    assert row.tg_message_id == 1000  # notification id stored as anchor


async def test_notify_giftee_prefix_uses_display_name(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.giver_pid, 7601, "santa_tg")
    message = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="giftee",
        sender_participant_id=uuid.UUID(pair.receiver_pid),
        body="спасибо!",
    )
    db_session.add(message)
    await db_session.commit()

    sender_name = (
        (
            await db_session.execute(
                select(User)
                .join(Participant, Participant.user_id == User.id)
                .where(Participant.id == uuid.UUID(pair.receiver_pid))
            )
        )
        .scalars()
        .one()
        .display_name
    )

    from app.bot.handlers import chat_bridge

    await chat_bridge.notify_chat_message(message.id)
    assert len(bot_stub.sent) == 1
    sent = bot_stub.sent[0]
    assert sent["chat_id"] == 7601
    assert sent["text"].startswith(f"[От подопечного {sender_name}]")


async def test_notify_no_telegram_id_is_noop(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)  # nobody bound
    message = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="тихое сообщение",
    )
    db_session.add(message)
    await db_session.commit()

    from app.bot.handlers import chat_bridge

    await chat_bridge.notify_chat_message(message.id)
    assert bot_stub.sent == []
    row = await db_session.get(ChatMessage, message.id)
    assert row.tg_message_id is None  # left NULL, chat flow unaffected


async def test_notify_bot_disabled_noop(client, db_session, bot_stub, monkeypatch) -> None:
    from app.bot.handlers import chat_bridge

    monkeypatch.setattr(dispatcher, "bot_enabled", lambda: False)
    pair = await _drawn_pair(client, db_session)
    message = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="никому не уйдёт",
    )
    db_session.add(message)
    await db_session.commit()
    await chat_bridge.notify_chat_message(message.id)
    assert bot_stub.sent == []


async def test_notify_truncates_long_body(
    client, db_session, bot_redis, bot_stub
) -> None:
    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.receiver_pid, 7702, "giftee_tg")
    message = ChatMessage(
        thread_id=uuid.UUID(pair.thread_id),
        sender_role="santa",
        sender_participant_id=uuid.UUID(pair.giver_pid),
        body="б" * 4000,
    )
    db_session.add(message)
    await db_session.commit()

    from app.bot.handlers import chat_bridge

    await chat_bridge.notify_chat_message(message.id)
    assert len(bot_stub.sent) == 1
    assert len(bot_stub.sent[0]["text"]) <= 3000


# --- Integration touchpoint: WS persist path notifies -------------------------


@pytest.mark.usefixtures("_ws_database")
async def test_ws_message_notifies_bound_counterpart(
    _app, client, db_session, fake_redis, bot_stub
) -> None:
    import asyncio

    import anyio

    pair = await _drawn_pair(client, db_session)
    await _bind(db_session, pair.receiver_pid, 7802, "giftee_tg")
    url = pair.santa_url()

    def santa_actions(ws) -> None:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "message", "body": "notified message"})
        own = ws.receive_json()
        assert own["type"] == "new_message"
        # Hold the socket open until the inline notification completes —
        # closing the socket cancels the server task mid-await otherwise.
        deadline = time.monotonic() + 10.0
        while len(bot_stub.sent) < 1:
            assert time.monotonic() < deadline, "notification never arrived"
            time.sleep(0.05)

    await asyncio.wait_for(
        anyio.to_thread.run_sync(_app_ws_job(_app, url, santa_actions)),
        timeout=15.0,
    )
    # notify_chat_message is awaited inline after publish: by the time the WS
    # job returned, the notification is done.
    assert len(bot_stub.sent) == 1
    sent = bot_stub.sent[0]
    assert sent["chat_id"] == 7802
    assert sent["text"].startswith("[От Тайного Санты]")
    assert "notified message" in sent["text"]
    row = (
        (
            await db_session.execute(
                select(ChatMessage).where(
                    ChatMessage.thread_id == uuid.UUID(pair.thread_id)
                )
            )
        )
        .scalars()
        .one()
    )
    assert row.tg_message_id == 1000

def _app_ws_job(app, url: str, actions):
    from starlette.testclient import TestClient

    def job() -> None:
        with TestClient(app).websocket_connect(url) as ws:
            actions(ws)

    return job
