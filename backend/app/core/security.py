"""JWT issuance/validation, Telegram Mini App initData validation, link tokens.

Security posture: every validation failure returns None / raises 401 — never a
500 — and no token value is ever logged.
"""

import hashlib
import hmac
import json
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qsl

import jwt
from fastapi import Cookie, Depends, Header, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.user import User

JWT_TTL_SECONDS = 7 * 86400
COOKIE_NAME = "wenyro_token"
AUTH_DATE_MAX_AGE_SECONDS = 86400  # initData auth_date must be < 24h old
LINK_TOKEN_TTL_SECONDS = 900
_LINK_KEY_PREFIX = "auth:link:"


def validate_init_data(init_data: str, bot_token: str) -> dict[str, object] | None:
    """Validate Telegram WebApp initData per the official algorithm.

    secret_key = HMAC_SHA256(b"WebAppData", bot_token);
    computed = HMAC_SHA256(secret_key, data_check_string).hexdigest() where
    data_check_string is every field except `hash`, sorted by key, joined as
    `key=value` with newlines, values raw percent-decoded. Also enforces
    auth_date freshness (<24h). Returns the parsed fields (with `user`
    decoded to a dict) or None on any failure.
    """
    if not bot_token or not init_data:
        return None
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True))
    except ValueError:
        return None
    received_hash = fields.pop("hash", None)
    if not received_hash or "auth_date" not in fields:
        return None
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    computed_hash = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    if not secrets.compare_digest(computed_hash.encode(), received_hash.encode()):
        return None
    try:
        auth_date = int(fields["auth_date"])
    except ValueError:
        return None
    if datetime.now(UTC).timestamp() - auth_date >= AUTH_DATE_MAX_AGE_SECONDS:
        return None
    try:
        user = json.loads(fields["user"])
    except (KeyError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(user, dict):
        return None
    fields["user"] = user
    return fields


def create_jwt(user_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(seconds=JWT_TTL_SECONDS),
    }
    return jwt.encode(
        payload, get_settings().jwt_secret.get_secret_value(), algorithm="HS256"
    )


def decode_jwt(token: str) -> str | None:
    """Return the `sub` claim for a valid, unexpired HS256 JWT, else None."""
    try:
        payload = jwt.decode(
            token, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"]
        )
        sub = payload.get("sub")
        return sub if isinstance(sub, str) else None
    except jwt.InvalidTokenError:
        return None


async def get_current_user(
    db: Annotated[AsyncSession, Depends(get_db)],
    token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> User:
    """Resolve the caller from the auth cookie or `Authorization: Bearer`.

    Mini App SDKs often send the header, browsers send the cookie — both work.
    """
    jwt_token: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        jwt_token = authorization[7:].strip() or None
    if not jwt_token and token:
        jwt_token = token
    sub = decode_jwt(jwt_token) if jwt_token else None
    user: User | None = None
    if sub:
        try:
            user = await db.get(User, uuid.UUID(sub))
        except ValueError:
            user = None
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="not_authenticated"
        )
    return user


async def create_link_token(redis_client: Redis, user_id: uuid.UUID) -> str:
    """Store a one-shot 15-minute link token for Telegram-bot account binding."""
    token = secrets.token_urlsafe(32)
    await redis_client.set(
        f"{_LINK_KEY_PREFIX}{token}",
        json.dumps({"user_id": str(user_id)}),
        ex=LINK_TOKEN_TTL_SECONDS,
    )
    return token


async def consume_link_token(redis_client: Redis, token: str) -> uuid.UUID | None:
    """Atomically pop the link token; returns the bound user_id or None."""
    if not token:
        return None
    value = await redis_client.getdel(f"{_LINK_KEY_PREFIX}{token}")
    if not value:
        return None
    try:
        return uuid.UUID(json.loads(value)["user_id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
