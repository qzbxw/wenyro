"""Inline keyboards for the Telegram bot.

The start keyboard is the Mini App entry: a single URL button pointing to
`<app_public_url>/r/<room_code>` — the room invite page.
"""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.core.config import get_settings

OPEN_APP_TEXT = "🎁 Открыть Wenyro"


def room_keyboard(room_code: str) -> InlineKeyboardMarkup:
    url = f"{get_settings().app_public_url}/r/{room_code}"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=OPEN_APP_TEXT, url=url)]]
    )
