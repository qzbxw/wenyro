"""aiogram bot wiring: lazy Bot/Dispatcher singletons + update feeding.

Lifecycle rules:
- The Bot is created lazily from settings on the first real update — importing
  the module never opens a network session.
- Tests inject a stub via `set_bot` BEFORE any update is fed; the real Bot is
  then never constructed at all (the app never touches Telegram from tests).
- `close_bot` is called from the app lifespan on shutdown and closes the HTTP
  session of a real Bot.

`feed_update` is the single entry the webhook route uses. Handler exceptions
are swallowed and logged: the webhook must answer 200 regardless (a 5xx would
make Telegram redeliver the same update forever).
"""

import logging

from aiogram import Bot, Dispatcher

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_bot: Bot | None = None
_dispatcher: Dispatcher | None = None


def bot_enabled() -> bool:
    return bool(get_settings().bot_token.get_secret_value())


def get_bot() -> Bot:
    global _bot
    if _bot is None:
        if not bot_enabled():
            raise RuntimeError("bot is disabled: BOT_TOKEN is not set")
        _bot = Bot(token=get_settings().bot_token.get_secret_value())
    return _bot


def set_bot(bot: Bot | None) -> None:
    """Replace the bot instance (tests inject a stub; shutdown resets it)."""
    global _bot
    _bot = bot


def get_dispatcher() -> Dispatcher:
    global _dispatcher
    if _dispatcher is None:
        # Handlers are imported lazily so importing this module stays cheap
        # and import cycles (chat_bridge -> api.v1.chat) cannot trigger.
        from app.bot.handlers import chat_bridge, start

        _dispatcher = Dispatcher()
        _dispatcher.include_router(start.router)
        _dispatcher.include_router(chat_bridge.router)
    return _dispatcher


async def feed_update(update: object) -> None:
    """Feed one parsed Telegram update; never raises."""
    if not bot_enabled():
        return
    try:
        await get_dispatcher().feed_update(get_bot(), update)  # type: ignore[arg-type]
    except Exception:
        logger.exception("bot update handling failed")


async def close_bot() -> None:
    """Close the bot HTTP session on shutdown (no-op when disabled/unused)."""
    global _bot, _dispatcher
    if _bot is not None:
        session = _bot.session
        try:
            await session.close()
        except Exception:
            logger.warning("bot session close failed", exc_info=True)
        _bot = None
    _dispatcher = None
