"""Anonymous real-time chat: thread list, history, read receipts, WS.

Status contract (Stage 07 brief):
- GET /rooms/{code}/chats: 404 for missing room AND for non-participants
  (no participant enumeration); [] before the draw.
- GET /chats/{thread_id}/messages and POST /chats/{thread_id}/read: 404 for a
  missing thread, 403 for anyone who is not one of the thread's two members
  (organizer included).
- WS /ws/chat/{thread_id} (app root, NOT under /api/v1): close 4401 when the
  JWT (query `access_token` or auth cookie) does not resolve, 4403 when the
  user is not a member of the thread (unknown thread closes 4403 too — same
  no-leak rationale as the REST 404), 4400 for malformed/invalid client
  payloads.

Zero-leak rule: a giftee never receives any real santa field. Wherever a
santa-sent message is serialized for the giftee — REST history, WS views, the
chats list — the sender is the masked santa object (same shape rooms.py uses
for zero-leak assignments): {role, label, avatar}.
"""

import asyncio
import contextlib
import json
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any, NamedTuple

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
)
from redis.asyncio import Redis
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.rooms import _get_room_or_404, _participant_or_none
from app.core import database
from app.core.database import get_db
from app.core.redis import get_redis
from app.core.security import COOKIE_NAME, decode_jwt, get_current_user
from app.models.chat import ChatMessage, ChatThread
from app.models.room import Assignment, Participant, Room
from app.models.user import User
from app.services import chat_hub

router = APIRouter(tags=["chat"])
ws_router = APIRouter(tags=["chat"])

MAX_BODY_LEN = 2000
UPLOAD_PREFIX = "/uploads/"
MAX_IMAGE_URL_LEN = 512  # chat_messages.image_url column width
WS_CLOSE_UNAUTHENTICATED = 4401
WS_CLOSE_FORBIDDEN = 4403
WS_CLOSE_INVALID = 4400

# Same masked santa object rooms.py hands out for zero-leak assignments:
# one consistent masked identity across the app.
MASKED_SANTA: dict[str, str] = {
    "role": "santa",
    "label": "Твой Тайный Санта",
    "avatar": "/mascot/santa-mask.svg",
}

MESSAGE_KEYS = {"message_id", "sender", "body", "image_url", "read_at", "created_at"}


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _serialize_message(viewer_role: str, message: ChatMessage, sender_card: dict) -> dict:
    """Serialize a message for ONE viewer role.

    viewer == sender -> sender "me"; giftee viewing a santa message -> masked
    object ONLY; santa viewing a giftee message -> the giftee's real card
    (the giftee is not secret from their santa).
    """
    sender: Any
    if message.sender_role == viewer_role:
        sender = "me"
    elif viewer_role == "giftee":
        sender = dict(MASKED_SANTA)
    else:
        sender = sender_card
    return {
        "message_id": str(message.id),
        "sender": sender,
        "body": message.body,
        "image_url": message.image_url,
        "read_at": _iso(message.read_at),
        "created_at": _iso(message.created_at),
    }


class ThreadCtx(NamedTuple):
    thread: ChatThread
    room: Room
    assignment: Assignment
    me: Participant | None
    my_role: str | None
    # role ("santa"|"giftee") -> real participant card of that side. Real cards
    # are only ever serialized to viewers allowed to see them (see
    # _serialize_message and the WS views pump).
    cards: dict[str, dict]


async def _load_thread_ctx(
    db: AsyncSession, thread_id: uuid.UUID, user: User | None
) -> ThreadCtx | None:
    """Thread + room + assignment (+ caller's role and real cards), or None
    when the thread does not exist."""
    row = (
        await db.execute(
            select(ChatThread, Room, Assignment)
            .join(Room, Room.id == ChatThread.room_id)
            .join(Assignment, Assignment.id == ChatThread.assignment_id)
            .where(ChatThread.id == thread_id)
        )
    ).first()
    if row is None:
        return None
    thread, room, assignment = row
    me: Participant | None = None
    my_role: str | None = None
    cards: dict[str, dict] = {}
    if user is not None:
        me = await _participant_or_none(db, room.id, user.id)
        if me is not None:
            if me.id == assignment.giver_participant_id:
                my_role = "santa"
            elif me.id == assignment.receiver_participant_id:
                my_role = "giftee"
            if my_role is not None:
                for role, pid in (
                    ("santa", assignment.giver_participant_id),
                    ("giftee", assignment.receiver_participant_id),
                ):
                    p, u = (
                        await db.execute(
                            select(Participant, User)
                            .join(User, Participant.user_id == User.id)
                            .where(Participant.id == pid)
                        )
                    ).one()
                    cards[role] = {
                        "participant_id": str(p.id),
                        "display_name": p.display_name_override or u.display_name,
                        "avatar_url": u.avatar_url,
                    }
    return ThreadCtx(thread, room, assignment, me, my_role, cards)


def _unread_condition(my_role: str):
    return (ChatMessage.sender_role != my_role) & (ChatMessage.read_at.is_(None))


class WsIdentity(NamedTuple):
    """Role data extracted from the short auth session; detached-safe."""

    my_role: str
    participant_id: uuid.UUID
    cards: dict[str, dict]


# --- REST -------------------------------------------------------------------


@router.get("/rooms/{code}/chats")
async def list_chats(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    room = await _get_room_or_404(db, code)
    me = await _participant_or_none(db, room.id, user.id)
    if me is None:
        # 404, not 403: same no-participant-enumeration rationale as
        # my-assignment in Stage 05.
        raise HTTPException(status_code=404, detail="not_a_participant")
    if room.status != "drawn":
        return []
    assignments = (
        await db.execute(
            select(Assignment).where(
                Assignment.room_id == room.id,
                or_(
                    Assignment.giver_participant_id == me.id,
                    Assignment.receiver_participant_id == me.id,
                ),
            )
        )
    ).scalars().all()
    threads = {
        t.assignment_id: t
        for t in (
            await db.execute(select(ChatThread).where(ChatThread.room_id == room.id))
        ).scalars().all()
    }
    out: list[dict] = []
    for assignment in assignments:
        my_role = "santa" if assignment.giver_participant_id == me.id else "giftee"
        thread = threads.get(assignment.id)
        if thread is None:
            continue
        other_role = "giftee" if my_role == "santa" else "santa"
        if other_role == "giftee":
            # I am the santa: my giftee is not secret from me.
            p, u = (
                await db.execute(
                    select(Participant, User)
                    .join(User, Participant.user_id == User.id)
                    .where(Participant.id == assignment.receiver_participant_id)
                )
            ).one()
            counterpart = {
                "participant_id": str(p.id),
                "display_name": p.display_name_override or u.display_name,
                "avatar_url": u.avatar_url,
            }
        else:
            # I am the giftee: the santa is ALWAYS the masked object.
            counterpart = dict(MASKED_SANTA)
        unread = (
            await db.execute(
                select(func.count())
                .select_from(ChatMessage)
                .where(ChatMessage.thread_id == thread.id, _unread_condition(my_role))
            )
        ).scalar_one()
        out.append(
            {
                "thread_id": str(thread.id),
                "room_code": room.code,
                "role": f"as_{my_role}",
                "counterpart": counterpart,
                "unread_count": unread,
            }
        )
    out.sort(key=lambda item: item["role"])
    return out


@router.get("/chats/{thread_id}/messages")
async def list_messages(
    thread_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    ctx = await _load_thread_ctx(db, thread_id, user)
    if ctx is None:
        raise HTTPException(status_code=404, detail="thread_not_found")
    if ctx.my_role is None:
        raise HTTPException(status_code=403, detail="not_a_thread_member")
    messages = (
        await db.execute(
            select(ChatMessage)
            .where(ChatMessage.thread_id == thread_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        )
    ).scalars().all()
    return [
        _serialize_message(ctx.my_role, msg, ctx.cards[msg.sender_role])
        for msg in messages
    ]


@router.post("/chats/{thread_id}/read")
async def mark_read(
    thread_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> dict:
    ctx = await _load_thread_ctx(db, thread_id, user)
    if ctx is None:
        raise HTTPException(status_code=404, detail="thread_not_found")
    if ctx.my_role is None:
        raise HTTPException(status_code=403, detail="not_a_thread_member")
    # One UPDATE: only the counterpart's messages, only unread ones. Idempotent
    # by construction (second call matches nothing -> updated 0).
    result = await db.execute(
        update(ChatMessage)
        .where(ChatMessage.thread_id == thread_id, _unread_condition(ctx.my_role))
        .values(read_at=func.now())
    )
    await db.commit()
    now = datetime.now(UTC)
    await chat_hub.publish(
        redis_client,
        thread_id,
        {"type": "messages_read", "reader_role": ctx.my_role, "at": now.isoformat()},
    )
    return {"updated": result.rowcount}


# --- WebSocket --------------------------------------------------------------


async def _pump(pubsub, websocket: WebSocket, my_role: str) -> None:
    """Bridge the thread's Redis channel to one socket.

    Each event is re-serialized for THIS side before send: a new_message's
    per-recipient view is picked by role, so the giftee's socket never even
    sees a payload containing a real santa field.
    """
    try:
        async for message in pubsub.listen():
            if not isinstance(message, dict) or message.get("type") != "message":
                continue  # subscribe/unsubscribe confirmations
            try:
                payload = json.loads(message["data"])
            except (KeyError, TypeError, json.JSONDecodeError):
                continue
            if payload.get("type") == "new_message":
                view = payload.get("views", {}).get(my_role)
                if view is None:
                    continue
                event = {"type": "new_message", **view}
            else:
                # typing / messages_read carry no sender identity beyond the
                # role the spec mandates.
                event = payload
            try:
                await websocket.send_json(event)
            except Exception:  # socket gone, stop pumping
                return
    except asyncio.CancelledError:
        pass
    except Exception:  # a dead pubsub must not kill the socket
        pass


@ws_router.websocket("/ws/chat/{thread_id}")
async def chat_socket(
    websocket: WebSocket,
    thread_id: uuid.UUID,
    access_token: Annotated[str | None, Query()] = None,
    redis_client: Redis = Depends(get_redis),
) -> None:
    """WS loop with NO connection-scoped DB session.

    A FastAPI `Depends(get_db)` here would keep one pooled connection checked
    out (idle in transaction) for the whole socket lifetime — 15 idle sockets
    drain the entire pool and wedge the backend. Instead: a SHORT session for
    auth + membership (closed before accept), then the receive loop runs with
    nothing checked out; each persisted message opens its own short session.
    The factory is read via the `database` module attribute so test overrides
    apply.
    """
    token = access_token or websocket.cookies.get(COOKIE_NAME)
    sub = decode_jwt(token) if token else None
    # Short session #1: auth + membership. Any transaction it opens is
    # released when the block exits.
    async with database.async_session_factory() as db:
        user: User | None = None
        if sub:
            try:
                user = await db.get(User, uuid.UUID(sub))
            except ValueError:
                user = None
        if user is None:
            await websocket.close(code=WS_CLOSE_UNAUTHENTICATED)
            return
        ctx = await _load_thread_ctx(db, thread_id, user)
        if ctx is None or ctx.my_role is None:
            await websocket.close(code=WS_CLOSE_FORBIDDEN)
            return
        identity = WsIdentity(my_role=ctx.my_role, participant_id=ctx.me.id, cards=ctx.cards)
    # Nothing is checked out from here on while the socket idles.

    await websocket.accept()
    pubsub = await chat_hub.subscribe(redis_client, thread_id)
    # ready: tells the client (and the tests) that the pubsub subscription is
    # live, so anything published from now on is guaranteed to arrive.
    await websocket.send_json({"type": "ready"})

    pump = asyncio.create_task(_pump(pubsub, websocket, identity.my_role))
    try:
        while True:
            try:
                data = await websocket.receive_json()
            except WebSocketDisconnect:
                return
            except ValueError:  # non-JSON frame
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            if not isinstance(data, dict) or data.get("type") not in ("message", "typing"):
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            if data["type"] == "typing":
                await chat_hub.publish(
                    redis_client, thread_id, {"type": "typing", "role": identity.my_role}
                )
                continue
            body = data.get("body")
            image_url = data.get("image_url")
            if not (body is None or isinstance(body, str)) or not (
                image_url is None or isinstance(image_url, str)
            ):
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            if not (body or image_url):
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            if body is not None and len(body) > MAX_BODY_LEN:
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            if image_url is not None and not image_url.startswith(UPLOAD_PREFIX):
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            if image_url is not None and len(image_url) > MAX_IMAGE_URL_LEN:
                # Column width (String(512)): reject BEFORE persistence so the
                # socket closes 4400 instead of dying on a DBAPIError.
                await websocket.close(code=WS_CLOSE_INVALID)
                return
            message = ChatMessage(
                thread_id=thread_id,
                sender_role=identity.my_role,
                sender_participant_id=identity.participant_id,
                body=body or "",
                image_url=image_url,
            )
            # Short session #2: persist one message, release immediately.
            async with database.async_session_factory() as msg_db:
                msg_db.add(message)
                await msg_db.commit()
                await msg_db.refresh(message)  # server-default created_at
            # Both per-recipient views are computed with DB access and
            # published together; each connected pump forwards only the
            # recipient's own view (see _pump).
            views = {
                role: _serialize_message(role, message, identity.cards[message.sender_role])
                for role in ("santa", "giftee")
            }
            await chat_hub.publish(
                redis_client, thread_id, {"type": "new_message", "views": views}
            )
            # Stage 08: best-effort Telegram notification to the counterpart
            # (stores the notification id as the row's tg_message_id reply
            # anchor). AWAITED, not a detached task: notify_chat_message
            # swallows every failure itself, and a task would race the test
            # suite and die silently with the request. Publishes already went
            # out above, so WS delivery is never delayed by Telegram.
            from app.bot.handlers import chat_bridge  # lazy: chat imports bot lazily

            await chat_bridge.notify_chat_message(message.id)
    finally:
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pump
        with contextlib.suppress(Exception):
            await pubsub.aclose()
