"""Stage 09 tests: push endpoints, unified notifier routing, reminder job.

Zero real network: pywebpush.webpush is stubbed at the app.services.notifier
import site (tests monkeypatch `notifier.webpush`), the Telegram leg runs
against the conftest StubBot (autouse bot_stub), and Redis is fakeredis via
monkeypatched `notifier.get_redis` (same pattern as the bot tests).
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from pywebpush import WebPushException
from sqlalchemy import select

from app.models.room import Assignment, Participant, Room
from app.models.user import PushSubscription, User
from app.models.wishlist import WishlistItem

_seq = iter(f"{i:04d}" for i in range(10000))

# The notifier module is imported INSIDE the module fixture: importing it at
# collection time would build app.core.database's engine singleton (and cache
# settings) before the _app fixture points DATABASE_URL at the pgserver socket.
notifier = None


@pytest.fixture(scope="module", autouse=True)
async def _push_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    global notifier
    import app.models  # noqa: F401
    import app.services.notifier as _notifier_mod
    from app.core.database import async_session_factory
    from app.models.base import Base

    notifier = _notifier_mod
    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture
def vapid_keys(monkeypatch) -> tuple[str, str]:
    """Dummy non-empty VAPID keys on the cached settings (the webpush call is
    mocked, so the values are never used for real crypto)."""
    pub, priv = "BPubKey_Dummy123", "PrivKey_Dummy123"
    s = _settings()
    monkeypatch.setattr(s, "vapid_public_key", pub)
    monkeypatch.setattr(s, "vapid_private_key", SecretStr(priv))
    return pub, priv


def _settings():
    from app.core.config import get_settings

    return get_settings()


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _guest(client, name: str | None = None) -> str:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/web-guest",
            json={"display_name": name or f"Guest {next(_seq)}"},
        )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def _mk_user(db_session, *, telegram_id: int | None = None) -> User:
    user = User(
        telegram_id=telegram_id,
        telegram_username=f"u{next(_seq)}",
        display_name=f"User {next(_seq)}",
        avatar_url="",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def _mk_sub(db_session, user: User, endpoint: str) -> PushSubscription:
    row = PushSubscription(
        user_id=user.id, endpoint=endpoint, p256dh="p256dh-" + endpoint[-4:], auth="auth1"
    )
    db_session.add(row)
    await db_session.commit()
    return row


def _stub_push(monkeypatch, calls: list[dict], fail: dict[str, object] | None = None):
    """Stub the pywebpush.webpush call at the notifier import site."""

    def fake_webpush(**kwargs):
        calls.append(kwargs)
        info = fail or {}
        if kwargs["subscription_info"]["endpoint"] in info:
            what = info[kwargs["subscription_info"]["endpoint"]]
            if what == 410:
                raise WebPushException(
                    "gone", response=SimpleNamespace(status_code=410)
                )
            raise what  # a generic Exception

    monkeypatch.setattr(notifier, "webpush", fake_webpush)


def _fake_redis(monkeypatch, fake_redis):
    monkeypatch.setattr(notifier, "get_redis", lambda: fake_redis)


def _notify_recorder(monkeypatch, calls: list[dict]):
    async def record(db, user_id, title, body, url="/"):
        calls.append(
            {
                "user_id": user_id,
                "title": title,
                "body": body,
                "url": url,
                "room_id": None,
            }
        )
        return {"telegram": None, "push_sent": 0, "push_removed": 0}

    monkeypatch.setattr(notifier, "notify_user", record)


# --- 1. vapid-key endpoint ----------------------------------------------------


async def test_vapid_key_set(client, vapid_keys) -> None:
    pub, _ = vapid_keys
    async with client() as ac:
        resp = await ac.get("/api/v1/push/vapid-key")
    assert resp.status_code == 200
    assert resp.json() == {"public_key": pub}


async def test_vapid_key_unset_empty_200(client, monkeypatch) -> None:
    monkeypatch.setattr(_settings(), "vapid_public_key", "")
    async with client() as ac:
        resp = await ac.get("/api/v1/push/vapid-key")
    assert resp.status_code == 200
    assert resp.json() == {"public_key": ""}


# --- 2. subscribe / unsubscribe ------------------------------------------------


async def _sub(client, token: str, endpoint: str, p256dh: str = "k1", auth: str = "a1"):
    async with client() as ac:
        return await ac.post(
            "/api/v1/push/subscribe",
            json={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
            headers=_h(token),
        )


async def _unsub(client, token: str, endpoint: str):
    async with client() as ac:
        # httpx AsyncClient.delete() takes no json kwarg -> use request().
        return await ac.request(
            "DELETE",
            "/api/v1/push/subscribe",
            json={"endpoint": endpoint},
            headers=_h(token),
        )


async def test_subscribe_creates_row(client, db_session, vapid_keys) -> None:
    token = await _guest(client)
    resp = await _sub(client, token, "https://push.example/abc")
    assert resp.status_code == 200
    assert resp.json() == {"status": "subscribed"}
    row = (
        await db_session.execute(select(PushSubscription).where(
            PushSubscription.endpoint == "https://push.example/abc"
        ))
    ).scalar_one()
    assert row.p256dh == "k1" and row.auth == "a1"


async def test_resubscribe_same_endpoint_updates_no_dup(
    client, db_session, vapid_keys
) -> None:
    token = await _guest(client)
    await _sub(client, token, "https://push.example/re", p256dh="old")
    resp = await _sub(client, token, "https://push.example/re", p256dh="new", auth="a2")
    assert resp.status_code == 200
    rows = (
        (
            await db_session.execute(
                select(PushSubscription).where(
                    PushSubscription.endpoint == "https://push.example/re"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].p256dh == "new" and rows[0].auth == "a2"


async def test_second_user_same_endpoint_rebinds(client, db_session, vapid_keys) -> None:
    name1, name2 = f"Owner {next(_seq)}", f"Taker {next(_seq)}"
    token1 = await _guest(client, name1)
    token2 = await _guest(client, name2)
    await _sub(client, token1, "https://push.example/rebind", p256dh="k1")
    resp = await _sub(client, token2, "https://push.example/rebind", p256dh="k2")
    assert resp.status_code == 200
    rows = (
        (
            await db_session.execute(
                select(PushSubscription).where(
                    PushSubscription.endpoint == "https://push.example/rebind"
                )
            )
        )
        .scalars()
        .all()
    )
    # No dup and no 500: the endpoint was rebound to the second caller.
    assert len(rows) == 1 and rows[0].p256dh == "k2"
    taker_id = (
        await db_session.execute(
            select(User.id).where(User.display_name == name2)
        )
    ).scalar_one()
    assert rows[0].user_id == taker_id


async def test_subscribe_invalid_body_422(client, vapid_keys) -> None:
    # Note: auth dependencies resolve BEFORE body validation, so an invalid
    # body with a VALID token is 422; without a token it is 401 (asserted
    # separately below).
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/push/subscribe", json={"endpoint": "x"}, headers=_h(token)
        )
        assert resp.status_code == 422  # keys missing
        resp = await ac.post(
            "/api/v1/push/subscribe",
            json={
                "endpoint": "https://" + "e" * 1100,
                "keys": {"p256dh": "a", "auth": "b"},
            },
            headers=_h(token),
        )
        assert resp.status_code == 422  # endpoint column is String(1024)


async def test_subscribe_unauthenticated_401(client) -> None:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/push/subscribe",
            json={"endpoint": "x", "keys": {"p256dh": "a", "auth": "b"}},
        )
        assert resp.status_code == 401


async def test_unsubscribe_removes_own_only(client, db_session, vapid_keys) -> None:
    owner = await _mk_user(db_session)
    other = await _mk_user(db_session)
    await _mk_sub(db_session, owner, "https://push.example/own2")
    await _mk_sub(db_session, other, "https://push.example/other")
    token = await _guest(client)
    # The caller has no row with that endpoint -> 404, and the row survives.
    resp = await _unsub(client, token, "https://push.example/other")
    assert resp.status_code == 404
    left = (
        (
            await db_session.execute(
                select(PushSubscription).where(
                    PushSubscription.endpoint == "https://push.example/other"
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(left) == 1 and left[0].user_id == other.id
    # Caller's own endpoint: removed.
    await _sub(client, token, "https://push.example/callers")
    resp = await _unsub(client, token, "https://push.example/callers")
    assert resp.status_code == 200
    assert resp.json() == {"status": "unsubscribed"}
    left = (
        await db_session.execute(
            select(PushSubscription).where(
                PushSubscription.endpoint == "https://push.example/callers"
            )
        )
    ).scalar_one_or_none()
    assert left is None


async def test_unsubscribe_invalid_body_422(client, vapid_keys) -> None:
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.request(
            "DELETE", "/api/v1/push/subscribe", json={}, headers=_h(token)
        )
        assert resp.status_code == 422


# --- 3. notify_user routing -----------------------------------------------------


async def test_notify_routes_telegram_and_push(
    db_session, bot_stub, monkeypatch, vapid_keys
) -> None:
    user = await _mk_user(db_session, telegram_id=777)
    await _mk_sub(db_session, user, "https://push.example/n1")
    await _mk_sub(db_session, user, "https://push.example/n2")
    calls: list[dict] = []
    _stub_push(monkeypatch, calls)
    result = await notifier.notify_user(
        db_session, user.id, "Заголовок", "Тело", url="/r/abc"
    )
    assert result == {"telegram": True, "push_sent": 2, "push_removed": 0}
    assert [s["chat_id"] for s in bot_stub.sent] == [777]
    assert bot_stub.sent[0]["text"].startswith("Заголовок")
    pub, priv = vapid_keys
    assert len(calls) == 2
    for call in calls:
        assert call["vapid_private_key"] == priv
        assert call["vapid_claims"] == {"sub": _settings().vapid_subject}
        assert call["data"] == '{"title": "Заголовок", "body": "Тело", "url": "/r/abc"}'
        assert call["subscription_info"]["keys"]["p256dh"].startswith("p256dh-")
        assert call["subscription_info"]["keys"]["auth"] == "auth1"


async def test_notify_410_removes_row_other_sent(
    db_session, bot_stub, monkeypatch, vapid_keys
) -> None:
    user = await _mk_user(db_session)
    sub_gone = await _mk_sub(db_session, user, "https://push.example/gone")
    await _mk_sub(db_session, user, "https://push.example/ok")
    calls: list[dict] = []
    _stub_push(monkeypatch, calls, fail={"https://push.example/gone": 410})
    result = await notifier.notify_user(db_session, user.id, "t", "b")
    assert result == {"telegram": None, "push_sent": 1, "push_removed": 1}
    # The 410 row is deleted, the healthy one is kept.
    assert (await db_session.get(PushSubscription, sub_gone.id)) is None
    kept = (
        await db_session.execute(
            select(PushSubscription).where(
                PushSubscription.endpoint == "https://push.example/ok"
            )
        )
    ).scalar_one()
    assert kept is not None


async def test_notify_generic_push_error_kept_no_raise(
    db_session, bot_stub, monkeypatch, vapid_keys
) -> None:
    user = await _mk_user(db_session)
    kept_sub = await _mk_sub(db_session, user, "https://push.example/oops")
    calls: list[dict] = []
    _stub_push(
        monkeypatch, calls, fail={"https://push.example/oops": RuntimeError("boom")}
    )
    result = await notifier.notify_user(db_session, user.id, "t", "b")
    assert result == {"telegram": None, "push_sent": 0, "push_removed": 0}
    # The failed subscription is kept for a retry on the next notify.
    assert (await db_session.get(PushSubscription, kept_sub.id)) is not None


async def test_notify_no_telegram_id_skips_telegram_leg(
    db_session, bot_stub, monkeypatch, vapid_keys
) -> None:
    user = await _mk_user(db_session)  # telegram_id is None
    await _mk_sub(db_session, user, "https://push.example/n3")
    calls: list[dict] = []
    _stub_push(monkeypatch, calls)
    result = await notifier.notify_user(db_session, user.id, "t", "b")
    assert result["telegram"] is None
    assert bot_stub.sent == []
    assert result["push_sent"] == 1


async def test_notify_vapid_unset_skips_push_leg(
    db_session, bot_stub, monkeypatch
) -> None:
    monkeypatch.setattr(_settings(), "vapid_public_key", "")
    monkeypatch.setattr(_settings(), "vapid_private_key", SecretStr(""))
    user = await _mk_user(db_session)
    await _mk_sub(db_session, user, "https://push.example/n4")
    calls: list[dict] = []
    _stub_push(monkeypatch, calls)
    result = await notifier.notify_user(db_session, user.id, "t", "b")
    assert result == {"telegram": None, "push_sent": 0, "push_removed": 0}
    assert calls == []


async def test_notify_user_with_nothing_no_crash(db_session, bot_stub, monkeypatch) -> None:
    monkeypatch.setattr(_settings(), "vapid_public_key", "")
    user = await _mk_user(db_session)
    result = await notifier.notify_user(db_session, user.id, "t", "b")
    assert result == {"telegram": None, "push_sent": 0, "push_removed": 0}


# --- 4. reminder job -------------------------------------------------------------


NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

_created_rooms: list[uuid.UUID] = []  # per-test rooms, removed by reminder_env


async def _mk_room(
    db_session,
    organizer: User,
    *,
    plan: str = "cupid_plus",
    status: str = "lobby",
    draw_in: timedelta | None = None,
    exchange_in: timedelta | None = None,
) -> Room:
    room = Room(
        code=f"R{next(_seq)}X",
        title=f"Room {next(_seq)}",
        organizer_id=organizer.id,
        draw_mode="honest",
        status=status,
        plan_code=plan,
        draw_date=NOW + draw_in if draw_in else None,
        exchange_date=NOW + exchange_in if exchange_in else None,
    )
    db_session.add(room)
    await db_session.commit()
    await db_session.refresh(room)
    _created_rooms.append(room.id)
    return room


async def _mk_participant(
    db_session, room: Room, user: User, *, gift_status: str | None = None
) -> Participant:
    values = {"room_id": room.id, "user_id": user.id}
    if gift_status:
        values["gift_status"] = gift_status
    participant = Participant(**values)
    db_session.add(participant)
    await db_session.commit()
    await db_session.refresh(participant)
    return participant


def _key(room: Room, user: User, kind: str) -> str:
    return f"remind:{room.id}:{user.id}:{kind}"


@pytest.fixture
async def reminder_env(monkeypatch, fake_redis, db_session) -> AsyncIterator[list[dict]]:
    """fakeredis + notify_user recorder + DB cleanup for reminder runs.

    The cleanup matters: rooms persist in the shared module DB, and a later
    test's fresh fakeredis has no dedup keys — without it the job would
    re-notify a previous test's room there and break its emptiness asserts.
    """
    calls: list[dict] = []
    _fake_redis(monkeypatch, fake_redis)
    _notify_recorder(monkeypatch, calls)
    yield calls
    if _created_rooms:
        from sqlalchemy import delete as _delete

        await db_session.execute(
            _delete(Assignment).where(Assignment.room_id.in_(_created_rooms))
        )
        await db_session.execute(
            _delete(WishlistItem).where(WishlistItem.room_id.in_(_created_rooms))
        )
        await db_session.execute(
            _delete(Participant).where(Participant.room_id.in_(_created_rooms))
        )
        await db_session.execute(_delete(Room).where(Room.id.in_(_created_rooms)))
        await db_session.commit()
        _created_rooms.clear()


async def test_wishlist_window_reminds_and_dedups(
    db_session, reminder_env, fake_redis
) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(db_session, organizer, draw_in=timedelta(hours=10))
    empty = await _mk_user(db_session)
    await _mk_participant(db_session, room, empty)
    await notifier.send_paid_room_reminders(now=NOW)
    assert len(reminder_env) == 1
    call = reminder_env[0]
    assert call["user_id"] == empty.id
    assert call["title"] == notifier.REMINDER_WISHLIST_TITLE
    assert call["url"] == f"/r/{room.code}"
    assert room.title in call["body"]
    # Dedup key set with EX = time left to the draw (~10h).
    ttl = await fake_redis.ttl(_key(room, empty, "wishlist"))
    assert 35990 <= ttl <= 36000
    # Second run at the same instant: no duplicate.
    await notifier.send_paid_room_reminders(now=NOW)
    assert len(reminder_env) == 1


async def test_wishlist_participant_with_items_not_reminded(
    db_session, reminder_env
) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(db_session, organizer, draw_in=timedelta(hours=10))
    filled = await _mk_user(db_session)
    await _mk_participant(db_session, room, filled)
    db_session.add(
        WishlistItem(user_id=filled.id, room_id=room.id, title="Кружка")
    )
    await db_session.commit()
    await notifier.send_paid_room_reminders(now=NOW)
    assert reminder_env == []


async def test_wishlist_free_plan_room_not_reminded(db_session, reminder_env) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(db_session, organizer, plan="free", draw_in=timedelta(hours=10))
    empty = await _mk_user(db_session)
    await _mk_participant(db_session, room, empty)
    await notifier.send_paid_room_reminders(now=NOW)
    assert reminder_env == []


async def test_wishlist_draw_date_past_and_future_outside_window(
    db_session, reminder_env
) -> None:
    organizer = await _mk_user(db_session)
    past = await _mk_room(db_session, organizer, draw_in=timedelta(hours=-1))
    late = await _mk_room(db_session, organizer, draw_in=timedelta(hours=25))
    for room in (past, late):
        await _mk_participant(db_session, room, await _mk_user(db_session))
    await notifier.send_paid_room_reminders(now=NOW)
    assert reminder_env == []


async def test_wishlist_room_drawn_not_lobby(db_session, reminder_env) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(
        db_session, organizer, status="drawn", draw_in=timedelta(hours=10)
    )
    await _mk_participant(db_session, room, await _mk_user(db_session))
    await notifier.send_paid_room_reminders(now=NOW)
    assert reminder_env == []


async def test_gift_window_reminds_pending_giver_only(
    db_session, reminder_env, fake_redis
) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(
        db_session, organizer, status="drawn", exchange_in=timedelta(hours=30)
    )
    pending = await _mk_user(db_session)
    bought = await _mk_user(db_session)
    p_pending = await _mk_participant(db_session, room, pending)
    p_bought = await _mk_participant(db_session, room, bought, gift_status="bought")
    receiver = await _mk_participant(db_session, room, await _mk_user(db_session))
    db_session.add(
        Assignment(
            room_id=room.id,
            giver_participant_id=p_pending.id,
            receiver_participant_id=receiver.id,
        )
    )
    db_session.add(
        Assignment(
            room_id=room.id,
            giver_participant_id=p_bought.id,
            receiver_participant_id=p_pending.id,
        )
    )
    await db_session.commit()
    await notifier.send_paid_room_reminders(now=NOW)
    assert [c["user_id"] for c in reminder_env] == [pending.id]
    assert reminder_env[0]["title"] == notifier.REMINDER_GIFT_TITLE
    assert reminder_env[0]["url"] == f"/r/{room.code}"
    ttl = await fake_redis.ttl(_key(room, pending, "gift"))
    assert 107990 <= ttl <= 108000


async def test_gift_window_free_plan_nothing(db_session, reminder_env) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(
        db_session,
        organizer,
        plan="free",
        status="drawn",
        exchange_in=timedelta(hours=30),
    )
    giver = await _mk_participant(db_session, room, await _mk_user(db_session))
    receiver = await _mk_participant(db_session, room, await _mk_user(db_session))
    db_session.add(
        Assignment(
            room_id=room.id,
            giver_participant_id=giver.id,
            receiver_participant_id=receiver.id,
        )
    )
    await db_session.commit()
    await notifier.send_paid_room_reminders(now=NOW)
    assert reminder_env == []


async def test_gift_window_lobby_status_nothing(db_session, reminder_env) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(db_session, organizer, exchange_in=timedelta(hours=30))
    await _mk_participant(db_session, room, await _mk_user(db_session))
    await notifier.send_paid_room_reminders(now=NOW)
    assert reminder_env == []


async def test_reminder_redis_down_never_crashes(db_session, monkeypatch) -> None:
    organizer = await _mk_user(db_session)
    room = await _mk_room(db_session, organizer, draw_in=timedelta(hours=10))
    await _mk_participant(db_session, room, await _mk_user(db_session))

    class _Down:
        def set(self, *a, **kw):
            raise ConnectionError("redis down")

    monkeypatch.setattr(notifier, "get_redis", lambda: _Down())
    calls: list[dict] = []
    _notify_recorder(monkeypatch, calls)
    await notifier.send_paid_room_reminders(now=NOW)  # must not raise
    assert calls == []  # reminder skipped, dedup unavailable


async def test_notify_no_user_row_is_noop(db_session, bot_stub, monkeypatch, vapid_keys) -> None:
    calls: list[dict] = []
    _stub_push(monkeypatch, calls)
    result = await notifier.notify_user(db_session, uuid.uuid4(), "t", "b")
    assert result == {"telegram": None, "push_sent": 0, "push_removed": 0}
