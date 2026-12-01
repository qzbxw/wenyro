"""POST /tg-webhook — Telegram update entrypoint on the app root.

Auth: the `X-Telegram-Bot-Api-Secret-Token` header must equal
`settings.bot_webhook_secret` (required whenever BOT_TOKEN is set; a missing
secret DENIES — fail closed, an unauthenticated webhook would let anyone
inject fake updates). Wrong/missing header → 403. `BOT_TOKEN` unset/empty →
503 (bot disabled, the app still boots).

Body parsing failures answer 400; handler exceptions never affect the
response — `dispatcher.feed_update` swallows and logs them, so the route
always answers 200 (Telegram would otherwise redeliver endlessly).
"""

import secrets

from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request

from app.bot import dispatcher
from app.core.config import get_settings

router = APIRouter(tags=["bot"])

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


@router.post("/tg-webhook")
async def tg_webhook(request: Request) -> dict:
    settings = get_settings()
    if not settings.bot_token.get_secret_value():
        raise HTTPException(status_code=503, detail="bot_disabled")
    expected = settings.bot_webhook_secret.get_secret_value()
    received = request.headers.get(SECRET_HEADER, "")
    if not expected or not secrets.compare_digest(received, expected):
        raise HTTPException(status_code=403, detail="invalid_webhook_secret")
    try:
        update = Update.model_validate(await request.json())
    except Exception:
        raise HTTPException(status_code=400, detail="invalid_update") from None
    await dispatcher.feed_update(update)
    return {"ok": True}
