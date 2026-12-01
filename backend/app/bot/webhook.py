"""POST /tg-webhook — Telegram update entrypoint on the app root.

Auth: the `X-Telegram-Bot-Api-Secret-Token` header must equal
`settings.bot_webhook_secret` (required whenever BOT_TOKEN is set; a missing
secret DENIES — fail closed, an unauthenticated webhook would let anyone
inject fake updates). Wrong/missing header → 403. `BOT_TOKEN` unset/empty →
503 (bot disabled, the app still boots).

Body parsing failures answer 400; handler exceptions never affect the
response — `dispatcher.feed_update` swallows and logs them, so the route
always answers 200 (Telegram would otherwise redeliver endlessly).

Redelivery duplicates are additionally blocked by an update_id dedup mark in
the app Redis (SET NX, 24h TTL, key `tg:update:<id>`): a duplicate is
answered 200 without being processed (a repeated bridged reply would
otherwise duplicate chat messages). Fail-open when Redis is unavailable:
the update is processed and the situation is logged.
"""

import logging
import secrets

from aiogram.types import Update
from fastapi import APIRouter, HTTPException, Request

from app.bot import dispatcher
from app.core.config import get_settings
from app.core.redis import get_redis

logger = logging.getLogger(__name__)

router = APIRouter(tags=["bot"])

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
# Telegram redelivers updates that were not answered 2xx quickly; bridged
# replies processed twice would duplicate chat messages. One dedup mark per
# update_id in Redis for 24h; duplicate -> 200 OK without processing.
UPDATE_DEDUP_TTL_SECONDS = 24 * 3600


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
    if not await _claim_update(update):
        return {"ok": True}  # duplicate redelivery: acknowledged, not processed
    await dispatcher.feed_update(update)
    return {"ok": True}


async def _claim_update(update: Update) -> bool:
    """Mark update_id as seen; False when it was already processed.

    Fail-open: when Redis is unavailable the update is processed (a duplicate
    reply is better than losing messages while Redis blips).
    """
    update_id = getattr(update, "update_id", None)
    if update_id is None:
        return True
    try:
        stored = await get_redis().set(
            f"tg:update:{update_id}", 1, nx=True, ex=UPDATE_DEDUP_TTL_SECONDS
        )
    except Exception:
        logger.warning(
            "tg-webhook dedup unavailable; processing update %s anyway", update_id
        )
        return True
    return bool(stored)
