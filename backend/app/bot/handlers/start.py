"""/start: festive greeting, Mini App invite button, account linking.

Payloads (deep-link `?start=` args):
- `r_<room_code>` — greeting + URL button to `<app_public_url>/r/<code>`.
  The code is validated against the 8-char room alphabet; anything invalid
  still greets, just without the button (never a raw error to the user).
- `link_<token>` — one-shot Stage 03 link token: binds users.telegram_id +
  telegram_username to the token's web user. The Telegram account must not
  already be bound to a DIFFERENT web user (conflict text, no silent rebind).
"""

import logging

from aiogram import Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message
from sqlalchemy import select

from app.bot import keyboards
from app.bot.dispatcher import bot_enabled
from app.core import database
from app.core.redis import get_redis
from app.core.security import consume_link_token
from app.models.user import User

logger = logging.getLogger(__name__)

router = Router(name="start")

# Same alphabet app/api/v1/rooms.py generates codes from.
ROOM_ALPHABET = set("ABCDEFGHJKMNPQRSTUVWXYZ23456789")

GREETING_PLAIN = (
    "🎄 Привет! Я — Wenyro, твой Тайный Санта-помощник.\n\n"
    "Создай комнату на сайте или открой приглашение от друзей — "
    "а я буду сообщать о новых сообщениях в чате!"
)
GREETING_ROOM = (
    "🎁 Тебя пригласили в комнату Тайного Санты!\n\n"
    "Жми кнопку — комната уже ждёт тебя."
)
LINK_SUCCESS = (
    "✅ Аккаунты связаны!\n\n"
    "Теперь я буду присылать сюда уведомления о новых сообщениях в чате — "
    "а на них можно отвечать прямо отсюда."
)
LINK_INVALID = (
    "⛔ Ссылка недействительна или устарела.\n"
    "Открой Wenyro и сгенерируй новую в настройках профиля."
)
LINK_CONFLICT = (
    "⚠️ Этот Telegram-аккаунт уже привязан к другому пользователю Wenyro."
)


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    if not bot_enabled() or message.from_user is None:
        return
    payload = (command.args or "").strip()
    if payload.startswith("link_"):
        await _handle_link(message, payload[len("link_") :])
        return
    code: str | None = None
    if payload.startswith("r_"):
        candidate = payload[len("r_") :]
        if len(candidate) == 8 and set(candidate) <= ROOM_ALPHABET:
            code = candidate
    if code is None:
        await message.answer(GREETING_PLAIN)
        return
    await message.answer(GREETING_ROOM, reply_markup=keyboards.room_keyboard(code))


async def _handle_link(message: Message, token: str) -> None:
    from_user = message.from_user
    if from_user is None:  # pragma: no cover - guarded in cmd_start
        return
    user_id = await consume_link_token(get_redis(), token)
    if user_id is None:
        await message.answer(LINK_INVALID)
        return
    async with database.async_session_factory() as db:
        user = await db.get(User, user_id)
        if user is None:
            await message.answer(LINK_INVALID)
            return
        clash = (
            (
                await db.execute(
                    select(User).where(
                        User.telegram_id == from_user.id, User.id != user.id
                    )
                )
            )
            .scalars()
            .first()
        )
        if clash is not None:
            await message.answer(LINK_CONFLICT)
            return
        user.telegram_id = from_user.id
        user.telegram_username = from_user.username or ""
        await db.commit()
    await message.answer(LINK_SUCCESS)
