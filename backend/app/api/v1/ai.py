"""AI Santa endpoints (Stage 10).

Rate limits (Redis counters on the injected client, fail-open when Redis is
down — established convention; the failed AI call does NOT refund the counter
because it is bumped before the DeepSeek call):
- public POST /api/v1/ai/suggest: 3/day per client IP. IP = first
  X-Forwarded-For value (port stripped), else request.client.host.
- POST /api/v1/rooms/{code}/ai-suggest: participants of the room only
  (404 not_a_participant for others — rooms.py convention);
  free -> 3/day per room, paid plans -> 30/day per room.

Counter keys: `ai:ip:<ip>:<YYYYMMDD>` and `ai:room:<room_id>:<YYYYMMDD>`
(UTC date), INCR then EXPIRE 90000s on the first increment.
"""

import ipaddress
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.rooms import _get_room_or_404, _participant_or_404
from app.core.database import get_db
from app.core.redis import get_redis
from app.core.security import get_current_user
from app.models.user import User
from app.services import ai_concierge
from app.services.ai_concierge import (
    AiBadResponse,
    AiDisabled,
    AiUnavailable,
    SuggestInput,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ai"])


def _today() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


def _seconds_to_utc_midnight() -> int:
    now = datetime.now(UTC)
    midnight = (now + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return max(int((midnight - now).total_seconds()), 1)


def _strip_port(value: str) -> str:
    """Drop a `host:port` suffix without mangling IPv6 literals."""
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        pass
    host, _, port = value.rpartition(":")
    if port.isdigit():
        try:
            ipaddress.ip_address(host)
            return host
        except ValueError:
            pass
    return value


def _client_ip(request: Request, x_forwarded_for: str | None) -> str:
    # TRUST ASSUMPTION: the client IP is taken from X-Forwarded-For (first
    # value) ONLY because production sits behind a sanitizing reverse proxy
    # (Caddy per docker-compose — the sole ingress, which sets/strips XFF).
    # If the app is directly reachable, a client can mint arbitrary XFF
    # values and bypass the public 3/day per-IP limit. Never expose the app
    # directly; see the security note in .env.example.
    raw = ""
    if x_forwarded_for:
        raw = x_forwarded_for.split(",")[0].strip()
    if not raw:
        raw = request.client.host if request.client else "unknown"
    return _strip_port(raw)


def _rate_limited_429(limit: int) -> JSONResponse:
    retry_after = _seconds_to_utc_midnight()
    return JSONResponse(
        status_code=429,
        content={
            "detail": "rate_limited",
            "limit": limit,
            "retry_after_seconds": retry_after,
        },
        headers={"Retry-After": str(retry_after)},
    )


async def _bump_and_check(redis: Redis, key: str, limit: int) -> JSONResponse | None:
    """INCR the daily counter; 429 response when the limit is exceeded.

    Redis unavailable -> fail-open (process the request, log the reason).
    The increment happens BEFORE the DeepSeek call and is not refunded on AI
    failure: every attempt consumes quota.
    """
    try:
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, ai_concierge.COUNTER_TTL_SECONDS)
    except Exception:
        logger.warning("ai rate-limit counter unavailable; fail-open for %s", key)
        return None
    if count > limit:
        return _rate_limited_429(limit)
    return None


async def _call_santa(body: SuggestInput) -> dict:
    try:
        ideas = await ai_concierge.generate_ideas(body)
    except AiDisabled:
        raise HTTPException(status_code=503, detail="ai_disabled") from None
    except AiUnavailable:
        raise HTTPException(status_code=502, detail="ai_unavailable") from None
    except AiBadResponse:
        raise HTTPException(status_code=502, detail="ai_bad_response") from None
    return {"ideas": ideas}


@router.post("/ai/suggest")
async def public_suggest(
    body: SuggestInput,
    request: Request,
    x_forwarded_for: Annotated[str | None, Header()] = None,
    redis: Redis = Depends(get_redis),
) -> dict:
    if not ai_concierge.enabled():
        raise HTTPException(status_code=503, detail="ai_disabled")
    ip = _client_ip(request, x_forwarded_for)
    key = f"ai:ip:{ip}:{_today()}"
    limited = await _bump_and_check(redis, key, ai_concierge.PUBLIC_DAILY_LIMIT)
    if limited is not None:
        return limited
    return await _call_santa(body)


@router.post("/rooms/{code}/ai-suggest")
async def room_suggest(
    code: str,
    body: SuggestInput,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> dict:
    room = await _get_room_or_404(db, code)
    # 404 (not 403) for non-participants, to avoid participant enumeration.
    await _participant_or_404(db, room, user)
    if not ai_concierge.enabled():
        raise HTTPException(status_code=503, detail="ai_disabled")
    limit = (
        ai_concierge.FREE_ROOM_DAILY_LIMIT
        if room.plan_code == "free"
        else ai_concierge.PAID_ROOM_DAILY_LIMIT
    )
    key = f"ai:room:{room.id}:{_today()}"
    limited = await _bump_and_check(redis, key, limit)
    if limited is not None:
        return limited
    return await _call_santa(body)
