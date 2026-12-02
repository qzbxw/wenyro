"""Stage 07 tests: anonymous chat — thread list, history, read receipts, WS.

REST tests use the standard async style; WS tests drive starlette's TestClient
(sync, portal loops) from worker threads via anyio.to_thread, with the app's
engine swapped to NullPool for the duration (see ws_database) so pooled
connections are never reused across event loops.
"""

import asyncio
import json
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.models.chat import ChatMessage, ChatThread
from app.models.room import Assignment, Participant, Room
from app.services import chat_hub
from tests.test_rooms import _draw, _guest, _make_room, _populate_room

MASKED_SANTA = {
    "role": "santa",
    "label": "Твой Тайный Санта",
    "avatar": "/mascot/santa-mask.svg",
}
WS_JOB_TIMEOUT = 15.0
MESSAGE_KEYS = {"message_id", "sender", "body", "image_url", "read_at", "created_at"}


@pytest.fixture(scope="module", autouse=True)
async def _chat_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    import app.models  # noqa: F401
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


@pytest.fixture
def ws_database(_app):
    """Swap the app's engine for a NullPool engine while TestClient jobs run.

    TestClient (and its WS sessions) run app code on fresh portal event loops
    in worker threads; a pooled asyncpg connection created on the pytest
    session loop cannot be reused there ("attached to a different loop").
    NullPool checks out a fresh connection per use and closes it on return,
    making the app's DB access safe from any loop.

    The NullPool subclass also COUNTS live checkouts (the equivalent of
    pg_stat_activity / pool.checkedout for a real pool), which the
    pool-exhaustion regression test asserts against.

    Yields (database module, counter dict with keys out/max/checkouts).
    """
    from app.core import database

    orig_engine, orig_factory = database.engine, database.async_session_factory
    counter = {"out": 0, "max": 0, "checkouts": 0}

    class CountingNullPool(NullPool):
        def _do_get(self):
            counter["out"] += 1
            counter["checkouts"] += 1
            counter["max"] = max(counter["max"], counter["out"])
            try:
                return super()._do_get()
            except BaseException:
                counter["out"] -= 1
                raise

        def _do_return_conn(self, record):
            counter["out"] -= 1
            super()._do_return_conn(record)

    new_engine = create_async_engine(orig_engine.url, poolclass=CountingNullPool)
    database.engine = new_engine
    database.async_session_factory = async_sessionmaker(
        new_engine, expire_on_commit=False
    )
    yield database, counter
    database.engine, database.async_session_factory = orig_engine, orig_factory
    asyncio.run(new_engine.dispose())


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@dataclass
class Pair:
    """The G->R assignment of a drawn 3-person room, with auth tokens."""

    code: str
    giver_pid: str
    receiver_pid: str
    thread_id: str
    token: dict[str, str]
    name: dict[str, str]
    avatar: dict[str, str]

    def santa_url(self) -> str:
        return f"/ws/chat/{self.thread_id}?access_token={self.token[self.giver_pid]}"


async def _drawn_pair(client, db_session: AsyncSession) -> Pair:
    from app.core.security import decode_jwt

    room, tokens = await _populate_room(client, 3)
    resp = await _draw(client, tokens[0], room["code"])
    assert resp.status_code == 200, resp.text
    room_id = (
        (await db_session.execute(select(Room).where(Room.code == room["code"])))
        .scalar_one()
        .id
    )
    assignment = (
        await db_session.execute(select(Assignment).where(Assignment.room_id == room_id))
    ).scalars().first()
    thread = (
        await db_session.execute(
            select(ChatThread).where(ChatThread.assignment_id == assignment.id)
        )
    ).scalar_one()
    parts = (
        await db_session.execute(
            select(Participant).where(Participant.room_id == room_id)
        )
    ).scalars().all()
    token_by_uid = {decode_jwt(t): t for t in tokens}
    token: dict[str, str] = {}
    name: dict[str, str] = {}
    avatar: dict[str, str] = {}
    for p in parts:
        pid = str(p.id)
        uid = str(p.user_id)
        token[pid] = token_by_uid[uid]
        name[pid] = p.display_name_override or ""
        avatar[pid] = ""
    return Pair(
        code=room["code"],
        giver_pid=str(assignment.giver_participant_id),
        receiver_pid=str(assignment.receiver_participant_id),
        thread_id=str(thread.id),
        token=token,
        name=name,
        avatar=avatar,
    )


async def _add_messages(db_session: AsyncSession, *messages: ChatMessage) -> None:
    # Explicit distinct created_at: Postgres now() is the transaction start
    # time, so rows inserted in one transaction would tie and fall back to
    # random-UUID id ordering.
    base = datetime.now(UTC)
    for i, message in enumerate(messages):
        message.created_at = base - timedelta(minutes=len(messages) - i)
    db_session.add_all(messages)
    await db_session.commit()


def _ws_job(app, url: str, actions) -> object:
    """Sync callable for anyio.to_thread.run_sync: opens a WS session, runs
    actions(ws) inside the connected context (context exit closes the socket)."""

    def job() -> None:
        with TestClient(app).websocket_connect(url) as ws:
            actions(ws)

    return job


def _connect_expect_close_job(app, url: str, expected_code: int) -> object:
    def job() -> None:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with TestClient(app).websocket_connect(url) as ws:
                ws.receive_json()
        assert exc_info.value.code == expected_code

    return job


def _send_expect_close_job(app, url: str, payload: object, expected_code: int) -> object:
    def job() -> None:
        with TestClient(app).websocket_connect(url) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json(payload)
            with pytest.raises(WebSocketDisconnect) as exc_info:
                ws.receive_json()
            assert exc_info.value.code == expected_code

    return job


# --- 1. GET /rooms/{code}/chats -----------------------------------------------


async def test_chats_before_draw_empty_404_401(client) -> None:
    organizer = await _guest(client)
    room = await _make_room(client, organizer)
    joiner = await _guest(client)
    async with client() as ac:
        joined = await ac.post(
            f"/api/v1/rooms/{room['code']}/join", headers=_h(joiner)
        )
        assert joined.status_code == 201
        before = await ac.get(
            f"/api/v1/rooms/{room['code']}/chats", headers=_h(organizer)
        )
        assert before.status_code == 200
        assert before.json() == []
        stranger = await _guest(client)
        assert (
            await ac.get(f"/api/v1/rooms/{room['code']}/chats", headers=_h(stranger))
        ).status_code == 404
        assert (await ac.get(f"/api/v1/rooms/{room['code']}/chats")).status_code == 401
        assert (
            await ac.get("/api/v1/rooms/ZZZZZZZZ/chats", headers=_h(organizer))
        ).status_code == 404


async def test_chats_after_draw_roles_counterparts_unread(client, db_session) -> None:
    pair = await _drawn_pair(client, db_session)
    await _add_messages(
        db_session,
        ChatMessage(
            thread_id=uuid.UUID(pair.thread_id),
            sender_role="santa",
            sender_participant_id=uuid.UUID(pair.giver_pid),
            body="santa one",
        ),
        ChatMessage(
            thread_id=uuid.UUID(pair.thread_id),
            sender_role="santa",
            sender_participant_id=uuid.UUID(pair.giver_pid),
            body="santa two",
        ),
    )

    async with client() as ac:
        santa_view = await ac.get(
            f"/api/v1/rooms/{pair.code}/chats",
            headers=_h(pair.token[pair.giver_pid]),
        )
        giftee_view = await ac.get(
            f"/api/v1/rooms/{pair.code}/chats",
            headers=_h(pair.token[pair.receiver_pid]),
        )
    assert santa_view.status_code == 200, santa_view.text
    assert giftee_view.status_code == 200, giftee_view.text
    santa_chats = santa_view.json()
    giftee_chats = giftee_view.json()
    assert len(santa_chats) == 2 and len(giftee_chats) == 2

    santa_entry = next(c for c in santa_chats if c["role"] == "as_santa")
    giftee_entry = next(c for c in giftee_chats if c["role"] == "as_giftee")
    assert santa_entry["thread_id"] == pair.thread_id == giftee_entry["thread_id"]
    assert santa_entry["room_code"] == pair.code == giftee_entry["room_code"]
    # Santa sees the real giftee card; giftee sees ONLY the masked santa object.
    assert set(santa_entry["counterpart"].keys()) == {
        "participant_id",
        "display_name",
        "avatar_url",
    }
    assert santa_entry["counterpart"]["participant_id"] == pair.receiver_pid
    assert giftee_entry["counterpart"] == MASKED_SANTA
    assert "sender_participant_id" not in json.dumps(giftee_entry)
    assert "participant_id" not in json.dumps(giftee_entry)
    # Unread: only messages from the OTHER side, only unread ones.
    assert santa_entry["unread_count"] == 0
    assert giftee_entry["unread_count"] == 2


# --- 2. GET /chats/{thread_id}/messages ----------------------------------------


async def test_messages_serialization_per_viewer_and_403(client, db_session) -> None:
    pair = await _drawn_pair(client, db_session)
    await _add_messages(
        db_session,
        ChatMessage(
            thread_id=uuid.UUID(pair.thread_id),
            sender_role="santa",
            sender_participant_id=uuid.UUID(pair.giver_pid),
            body="from santa",
        ),
        ChatMessage(
            thread_id=uuid.UUID(pair.thread_id),
            sender_role="giftee",
            sender_participant_id=uuid.UUID(pair.receiver_pid),
            body="from giftee",
        ),
    )
    stranger = await _guest(client)

    async with client() as ac:
        giftee_msgs = await ac.get(
            f"/api/v1/chats/{pair.thread_id}/messages",
            headers=_h(pair.token[pair.receiver_pid]),
        )
        santa_msgs = await ac.get(
            f"/api/v1/chats/{pair.thread_id}/messages",
            headers=_h(pair.token[pair.giver_pid]),
        )
        stranger_msgs = await ac.get(
            f"/api/v1/chats/{pair.thread_id}/messages", headers=_h(stranger)
        )
        unknown = await ac.get(
            f"/api/v1/chats/{uuid.uuid4()}/messages",
            headers=_h(pair.token[pair.giver_pid]),
        )
    assert giftee_msgs.status_code == 200, giftee_msgs.text
    assert santa_msgs.status_code == 200, santa_msgs.text
    assert stranger_msgs.status_code == 403
    assert unknown.status_code == 404

    giftee_view = giftee_msgs.json()
    santa_view = santa_msgs.json()
    assert [m["body"] for m in giftee_view] == ["from santa", "from giftee"]
    for msg in giftee_view + santa_view:
        assert set(msg.keys()) == MESSAGE_KEYS
        assert msg["read_at"] is None and msg["created_at"] is not None
    # ZERO-LEAK, exact key-set: the santa-sent message as seen by the giftee
    # carries only the masked object — no sender_participant_id, no telegram,
    # no real avatar.
    assert set(giftee_view[0]["sender"].keys()) == {"role", "label", "avatar"}
    assert giftee_view[0]["sender"] == MASKED_SANTA
    assert "sender_participant_id" not in json.dumps(giftee_view)
    assert giftee_view[1]["sender"] == "me"  # own message
    assert santa_view[0]["sender"] == "me"
    giftee_card = santa_view[1]["sender"]  # santa sees their real giftee
    assert set(giftee_card.keys()) == {"participant_id", "display_name", "avatar_url"}
    assert giftee_card["participant_id"] == pair.receiver_pid


# --- 3. POST /chats/{thread_id}/read -------------------------------------------


async def test_read_receipts_idempotent_and_publishes(
    client, db_session, fake_redis
) -> None:
    pair = await _drawn_pair(client, db_session)
    await _add_messages(
        db_session,
        ChatMessage(
            thread_id=uuid.UUID(pair.thread_id),
            sender_role="santa",
            sender_participant_id=uuid.UUID(pair.giver_pid),
            body="unread santa",
        ),
        ChatMessage(
            thread_id=uuid.UUID(pair.thread_id),
            sender_role="giftee",
            sender_participant_id=uuid.UUID(pair.receiver_pid),
            body="giftee own",
        ),
    )

    pubsub = fake_redis.pubsub()
    await pubsub.subscribe(chat_hub.channel(uuid.UUID(pair.thread_id)))

    async with client() as ac:
        first = await ac.post(
            f"/api/v1/chats/{pair.thread_id}/read",
            headers=_h(pair.token[pair.receiver_pid]),
        )
        second = await ac.post(
            f"/api/v1/chats/{pair.thread_id}/read",
            headers=_h(pair.token[pair.receiver_pid]),
        )
    assert first.status_code == 200 and second.status_code == 200
    assert first.json() == {"updated": 1}  # only the santa's message
    assert second.json() == {"updated": 0}  # idempotent

    rows = (
        (
            await db_session.execute(
                select(ChatMessage).where(ChatMessage.thread_id == uuid.UUID(pair.thread_id))
            )
        )
        .scalars()
        .all()
    )
    by_body = {r.body: r for r in rows}
    assert by_body["unread santa"].read_at is not None
    assert by_body["giftee own"].read_at is None  # own message untouched

    assert await pubsub.get_message(timeout=5) is not None  # subscribe confirmation
    event = await pubsub.get_message(timeout=5)
    assert event is not None and event["type"] == "message"
    payload = json.loads(event["data"])
    assert payload["type"] == "messages_read"
    assert payload["reader_role"] == "giftee"
    assert payload["at"]
    await pubsub.aclose()


# --- 4. WebSocket --------------------------------------------------------------


async def test_ws_both_sides_receive_and_persist(
    _app, client, db_session, fake_redis, ws_database
) -> None:
    pair = await _drawn_pair(client, db_session)
    giftee_url = f"/ws/chat/{pair.thread_id}?access_token={pair.token[pair.receiver_pid]}"

    collected: list[dict] = []

    def giftee_actions(ws) -> None:
        assert ws.receive_json()["type"] == "ready"
        collected.append({"type": "_subscribed"})  # local readiness marker
        while len([e for e in collected if e["type"] != "_subscribed"]) < 3:
            collected.append(ws.receive_json())

    def santa_actions(ws) -> None:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "message", "body": "привет от санты"})
        own = ws.receive_json()
        assert own["type"] == "new_message"
        assert own["sender"] == "me"
        assert own["body"] == "привет от санты"
        ws.send_json({"type": "typing"})
        # Wait for our own typing echo before closing: the server loop now
        # also runs the (awaited) Telegram notification between persist and
        # its next receive, so closing immediately here would race the
        # typing publication (Stage 08).
        typing_echo = ws.receive_json()
        assert typing_echo == {"type": "typing", "role": "santa"}

    giftee_task = asyncio.create_task(
        anyio.to_thread.run_sync(_ws_job(_app, giftee_url, giftee_actions))
    )
    deadline = time.monotonic() + WS_JOB_TIMEOUT
    while not any(e["type"] == "_subscribed" for e in collected):
        if giftee_task.done():
            pytest.fail(f"giftee job died early: {giftee_task.exception()!r}")
        assert time.monotonic() < deadline, "giftee never became ready"
        await asyncio.sleep(0.01)

    await asyncio.wait_for(
        anyio.to_thread.run_sync(
            _ws_job(_app, pair.santa_url(), santa_actions)
        ),
        timeout=WS_JOB_TIMEOUT,
    )
    while len([e for e in collected if e["type"] != "_subscribed"]) < 2:
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)
    async with client() as ac:
        read_resp = await ac.post(
            f"/api/v1/chats/{pair.thread_id}/read",
            headers=_h(pair.token[pair.giver_pid]),
        )
    assert read_resp.status_code == 200
    await asyncio.wait_for(giftee_task, timeout=WS_JOB_TIMEOUT)

    events = [e for e in collected if e["type"] != "_subscribed"]
    assert [e["type"] for e in events] == [
        "new_message",
        "typing",
        "messages_read",
    ]
    new_message = events[0]
    assert set(new_message["sender"].keys()) == {"role", "label", "avatar"}
    assert new_message["sender"] == MASKED_SANTA
    assert new_message["body"] == "привет от санты"
    # No sender identity anywhere in the giftee's copy.
    dumped = json.dumps(events)
    assert "sender_participant_id" not in dumped
    assert pair.giver_pid not in dumped
    assert events[1] == {"type": "typing", "role": "santa"}
    assert events[2]["type"] == "messages_read"
    assert events[2]["reader_role"] == "santa"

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
    assert len(rows) == 1  # typing was NOT persisted
    row = rows[0]
    assert row.sender_role == "santa"
    assert str(row.sender_participant_id) == pair.giver_pid
    assert row.body == "привет от санты"
    assert row.image_url is None
    assert row.tg_message_id is None
    assert row.read_at is None


async def test_ws_closes_unauth_and_non_member(
    _app, client, db_session, ws_database
) -> None:
    pair = await _drawn_pair(client, db_session)
    outsider = await _guest(client)

    cases = [
        (f"/ws/chat/{pair.thread_id}", 4401),  # no token at all
        (f"/ws/chat/{pair.thread_id}?access_token=garbage", 4401),
        (f"/ws/chat/{pair.thread_id}?access_token={outsider}", 4403),
    ]
    for url, expected in cases:
        await asyncio.wait_for(
            anyio.to_thread.run_sync(
                _connect_expect_close_job(_app, url, expected)
            ),
            timeout=WS_JOB_TIMEOUT,
        )


async def test_ws_invalid_payloads_rejected_without_persist(
    _app, client, db_session, fake_redis, ws_database
) -> None:
    pair = await _drawn_pair(client, db_session)
    url = pair.santa_url()

    bad_payloads: list[object] = [
        {},  # neither body nor image_url
        {"type": "message", "body": "", "image_url": None},
        {"type": "message", "body": "x" * 2001},
        {"type": "message", "image_url": "http://evil.example/x.webp"},
        {"type": "message", "image_url": "/not-uploads/x.webp"},
        {"type": "message", "image_url": "/uploads/" + "a" * 512},  # > col width 512
        {"type": "message", "body": 42},
        {"type": "unknown"},
    ]
    for payload in bad_payloads:
        await asyncio.wait_for(
            anyio.to_thread.run_sync(
                _send_expect_close_job(_app, url, payload, 4400)
            ),
            timeout=WS_JOB_TIMEOUT,
        )

    count = (
        await db_session.execute(
            select(func.count())
            .select_from(ChatMessage)
            .where(ChatMessage.thread_id == uuid.UUID(pair.thread_id))
        )
    ).scalar_one()
    assert count == 0


async def test_ws_idle_sockets_hold_no_db_checkout(
    _app, client, db_session, fake_redis, ws_database
) -> None:
    """I-1 regression: idle WS sockets must hold NO pooled DB connection.

    16 concurrent sockets (more than the production pool 5+10) stay open and
    idle; a checkout-counting pool must show 0 live connections while they
    idle, and REST /health (which needs a DB checkout) must succeed
    concurrently. Before the fix every idle socket held one connection
    ("idle in transaction"), so 15+ sockets exhausted the pool.
    """
    _database, counter = ws_database
    pair = await _drawn_pair(client, db_session)
    url = f"/ws/chat/{pair.thread_id}?access_token={pair.token[pair.giver_pid]}"
    n_sockets = 16
    ready: list[bool] = []
    close_evt = threading.Event()

    def sock_job() -> None:
        with TestClient(_app).websocket_connect(url) as ws:
            ws.receive_json()  # ready
            ready.append(True)
            assert close_evt.wait(30)  # stay idle (open) until told to close

    tasks = [
        asyncio.create_task(anyio.to_thread.run_sync(sock_job))
        for _ in range(n_sockets)
    ]
    # Readiness wait gets its own generous budget: under a loaded CI host the
    # 16 thread-pool handshakes can be slow to all report ready, and a tight
    # deadline here flakes the test without testing anything new (the real
    # assertions are: all 16 ready, and 0 DB checkouts while idle).
    deadline = time.monotonic() + 2 * WS_JOB_TIMEOUT
    while len(ready) < n_sockets:
        assert time.monotonic() < deadline, f"only {len(ready)} sockets became ready"
        await asyncio.sleep(0.01)

    # All 16 sockets open and idle: no connection may be checked out.
    assert counter["out"] == 0, counter

    # A DB-touching REST request must succeed concurrently.
    async with client() as ac:
        health = await ac.get("/api/v1/health")
    assert health.status_code == 200, health.text
    assert health.json()["db"] is True

    close_evt.set()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=WS_JOB_TIMEOUT)
    assert counter["out"] == 0  # balanced checkouts/checkins after close
    # Note: counter["max"] may briefly exceed the production pool size during
    # the connect burst — auth sessions are milliseconds long, so a real pool
    # just queues them; the regression property is that IDLE sockets hold
    # nothing (asserted above via out == 0).


async def test_ws_image_message_roundtrip(
    _app, client, db_session, fake_redis, ws_database
) -> None:
    pair = await _drawn_pair(client, db_session)
    giftee_url = f"/ws/chat/{pair.thread_id}?access_token={pair.token[pair.receiver_pid]}"

    def actions(ws) -> None:
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "message", "image_url": "/uploads/abc.webp"})
        own = ws.receive_json()
        assert own["type"] == "new_message"
        assert own["sender"] == "me"
        assert own["image_url"] == "/uploads/abc.webp"
        assert own["body"] == ""

    await asyncio.wait_for(
        anyio.to_thread.run_sync(_ws_job(_app, giftee_url, actions)),
        timeout=WS_JOB_TIMEOUT,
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
    assert len(rows) == 1
    assert rows[0].sender_role == "giftee"
    assert str(rows[0].sender_participant_id) == pair.receiver_pid
    assert rows[0].image_url == "/uploads/abc.webp"
    assert rows[0].body == ""
