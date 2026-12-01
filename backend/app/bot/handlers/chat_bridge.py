"""Two-way chat bridge between the anonymous Wenyro chat and Telegram.

Notification (outgoing): `notify_chat_message(message_id)` is called after
every persisted chat message — from the Stage 07 WS persist path and from the
bridge reply path below. It loads message → thread → assignment → roles with
its own short DB session; when the counterpart user has a bound `telegram_id`
and the bot is enabled, it sends the notification via `bot.send_message` and
stores its `message_id` as the ORIGINAL row's `tg_message_id` — the anchor the
recipient can reply to. Prefix: santa → `[От Тайного Санты]`, giftee →
`[От подопечного <real name>]` (participant display_name_override ?? user
display_name). Best-effort: any failure is logged, `tg_message_id` stays NULL
and the chat flow is never broken.

Reply (incoming): a Telegram message replying to a previously sent
notification is resolved by `tg_message_id`, membership is checked against the
thread's assignment, the message is persisted and published to Redis Pub/Sub
with the same per-recipient `new_message` serialization the WS path uses — so
it is indistinguishable on the WebSocket side from a WS-sent message.

Policy for odd replies (documented choice): a reply to an unknown/foreign
`tg_message_id` and a reply from a room participant who is not a member of
this thread are silently ignored (no error to the user); a Telegram user with
no bound web account gets one polite hint to open the web app. Only replies
are bridged; plain (non-reply) messages do nothing.
"""

import asyncio
import logging
import uuid

from aiogram import Router
from aiogram.types import Message
from sqlalchemy import select

from app.api.v1.chat import MAX_BODY_LEN, _serialize_message
from app.bot.dispatcher import bot_enabled, get_bot
from app.core import database
from app.core.redis import get_redis
from app.models.chat import ChatMessage, ChatThread
from app.models.room import Assignment, Participant
from app.models.user import User
from app.services import chat_hub

logger = logging.getLogger(__name__)

router = Router(name="chat_bridge")

SANTA_PREFIX = "[От Тайного Санты]"
MAX_NOTIFICATION_LEN = 3000
# Hard cap on the whole notification leg (DB + send). A hung Telegram call
# must never stall the WS loop or the webhook response; on timeout the chat
# flow continues untouched: log, tg_message_id stays NULL.
NOTIFY_TIMEOUT_SECONDS = 10.0
NOT_LINKED_TEXT = (
    "🔒 Я пока не знаю, кто ты в Wenyro.\n"
    "Открой web-приложение и привяжи аккаунт через профиль, "
    "чтобы общаться отсюда."
)


def notification_text(sender_role: str, sender_name: str, body: str) -> str:
    """Prefix + body, truncated so the total stays <= 3000 chars."""
    prefix = SANTA_PREFIX if sender_role == "santa" else f"[От подопечного {sender_name}]"
    if body:
        max_body = MAX_NOTIFICATION_LEN - len(prefix) - 1
        return f"{prefix}\n{body[:max_body]}" if max_body > 0 else prefix
    return prefix


async def notify_chat_message(message_id: uuid.UUID) -> bool:
    """Best-effort Telegram notification for a persisted message.

    Returns True only when a notification was sent and anchored. Never
    raises; the whole leg is capped by NOTIFY_TIMEOUT_SECONDS so a hung
    Telegram call cannot stall the WS loop or the webhook response.
    """
    if not bot_enabled():
        return False
    try:
        await asyncio.wait_for(
            _send_notification(message_id), NOTIFY_TIMEOUT_SECONDS
        )
    except TimeoutError:
        logger.warning(
            "telegram notification timed out after %.1fs for message %s",
            NOTIFY_TIMEOUT_SECONDS,
            message_id,
        )
        return False
    except Exception:
        logger.exception("telegram notification failed for message %s", message_id)
        return False
    return True


async def _send_notification(message_id: uuid.UUID) -> None:
    async with database.async_session_factory() as db:
        message = await db.get(ChatMessage, message_id)
        if message is None:
            return
        assignment = (
            await db.execute(
                select(Assignment)
                .join(ChatThread, ChatThread.assignment_id == Assignment.id)
                .where(ChatThread.id == message.thread_id)
            )
        ).scalar_one_or_none()
        if assignment is None:
            return
        santa_pid = assignment.giver_participant_id
        giftee_pid = assignment.receiver_participant_id
        sender_pid, recipient_pid = (
            (santa_pid, giftee_pid)
            if message.sender_role == "santa"
            else (giftee_pid, santa_pid)
        )
        sender_p, sender_u = (
            await db.execute(
                select(Participant, User)
                .join(User, User.id == Participant.user_id)
                .where(Participant.id == sender_pid)
            )
        ).one()
        recipient_p, recipient_u = (
            await db.execute(
                select(Participant, User)
                .join(User, User.id == Participant.user_id)
                .where(Participant.id == recipient_pid)
            )
        ).one()
        if recipient_u.telegram_id is None:
            return
        sender_name = sender_p.display_name_override or sender_u.display_name
        bot = get_bot()
        sent = await bot.send_message(
            chat_id=recipient_u.telegram_id,
            text=notification_text(message.sender_role, sender_name, message.body),
        )
        # The notification's own id becomes the recipient's reply anchor.
        message.tg_message_id = sent.message_id
        await db.commit()


@router.message()
async def on_message(message: Message) -> None:
    """Catch-all after the /start router: only replies are bridged."""
    if message.text and message.text.startswith("/"):
        return  # commands are never bridged
    from_user = message.from_user
    replied = message.reply_to_message
    if from_user is None or replied is None or replied.message_id is None:
        return  # plain (non-reply) traffic is not part of the bridge
    text = message.text or message.caption or ""
    if not text:
        return
    await _bridge_reply(message, from_user.id, replied.message_id, text[:MAX_BODY_LEN])


async def _bridge_reply(message: Message, tg_id: int, anchor_id: int, text: str) -> None:
    async with database.async_session_factory() as db:
        anchor = (
            await db.execute(
                select(ChatMessage).where(ChatMessage.tg_message_id == anchor_id)
            )
        ).scalar_one_or_none()
        if anchor is None:
            return  # unknown/foreign anchor: silent ignore
        owner = (
            await db.execute(select(User).where(User.telegram_id == tg_id))
        ).scalar_one_or_none()
        if owner is None:
            await message.answer(NOT_LINKED_TEXT)
            return
        row = (
            await db.execute(
                select(ChatThread, Assignment)
                .join(Assignment, Assignment.id == ChatThread.assignment_id)
                .where(ChatThread.id == anchor.thread_id)
            )
        ).first()
        if row is None:
            return
        thread, assignment = row
        me = (
            await db.execute(
                select(Participant).where(
                    Participant.room_id == thread.room_id,
                    Participant.user_id == owner.id,
                )
            )
        ).scalar_one_or_none()
        if me is None:
            return  # not even a room member: silent ignore
        if me.id == assignment.giver_participant_id:
            sender_role = "santa"
        elif me.id == assignment.receiver_participant_id:
            sender_role = "giftee"
        else:
            return  # in the room, but not a member of THIS thread: silent ignore
        new_message = ChatMessage(
            thread_id=thread.id,
            sender_role=sender_role,
            sender_participant_id=me.id,
            body=text,
        )
        db.add(new_message)
        await db.commit()
        await db.refresh(new_message)  # server-default created_at
        sender_card = {
            "participant_id": str(me.id),
            "display_name": me.display_name_override or owner.display_name,
            "avatar_url": owner.avatar_url,
        }
        views = {
            role: _serialize_message(role, new_message, sender_card)
            for role in ("santa", "giftee")
        }
    await chat_hub.publish(
        get_redis(), thread.id, {"type": "new_message", "views": views}
    )
    # The counterpart's notification stores ITS id as the new row's
    # tg_message_id (their next reply anchor). Best-effort, never raises.
    await notify_chat_message(new_message.id)
