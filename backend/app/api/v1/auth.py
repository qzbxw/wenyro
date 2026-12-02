"""Auth endpoints: Telegram Mini App initData, web-guest login, link tokens,
guest-session recovery links, /me (Stage 17).

Recovery links (Stage 17): a room participant can mint a one-shot, 90-day
Redis token that restores their HttpOnly session on any device via
GET /auth/recovery/redeem?rk=... — the guard against a lost guest session
(the JWT cookie dies with the browser storage, the room stays).
"""

import secrets
import uuid
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, model_validator
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.redis import get_redis
from app.core.security import (
    COOKIE_NAME,
    JWT_TTL_SECONDS,
    LINK_TOKEN_TTL_SECONDS,
    create_jwt,
    create_link_token,
    get_current_user,
    validate_init_data,
)
from app.models.room import Participant, Room
from app.models.user import User

router = APIRouter(prefix="/auth", tags=["auth"])

# 90 days: a guest session that outlives the device (browser storage is
# volatile; the room must stay reachable). One-shot tokens live in Redis.
RECOVERY_LINK_TTL_SECONDS = 90 * 86400  # 7 776 000
_RECOVERY_KEY_PREFIX = "recovery:"


class TelegramAuthRequest(BaseModel):
    init_data: str


class WebGuestRequest(BaseModel):
    display_name: str = Field(min_length=1)
    email: str | None = None


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1)
    avatar_url: str | None = None
    birthday: date | None = None
    email: str | None = None

    @model_validator(mode="after")
    def reject_explicit_null_for_not_null_columns(self) -> "UserUpdate":
        # display_name / avatar_url are NOT NULL in users; an explicit JSON
        # null would blow up at commit with a 500, so reject it here (422).
        for field in ("display_name", "avatar_url"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


def _set_auth_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=JWT_TTL_SECONDS,
        httponly=True,
        secure=settings.secure_cookies and not settings.mock_payments,
        samesite="lax",
        path="/",
    )


def _user_payload(user: User) -> dict:
    return {
        "id": str(user.id),
        "display_name": user.display_name,
        "avatar_url": user.avatar_url,
        "email": user.email,
        "birthday": user.birthday.isoformat() if user.birthday else None,
        "telegram_id": user.telegram_id,
        "telegram_username": user.telegram_username,
        "created_at": user.created_at.isoformat(),
    }


@router.post("/telegram")
async def auth_telegram(
    body: TelegramAuthRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict:
    settings = get_settings()
    fields = validate_init_data(body.init_data, settings.bot_token.get_secret_value())
    if fields is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_init_data"
        )
    tg_user: dict = fields["user"]  # type: ignore[assignment]  # validated dict
    telegram_id = tg_user.get("id")
    if not isinstance(telegram_id, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_init_data"
        )
    first = tg_user.get("first_name")
    last = tg_user.get("last_name")
    display_name = (
        tg_user.get("display_name")
        or " ".join(str(p) for p in (first, last) if p)
        or tg_user.get("username")
        or ""
    )
    result = await db.execute(select(User).where(User.telegram_id == telegram_id))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(
            telegram_id=telegram_id,
            telegram_username="",
            display_name=str(display_name),
            avatar_url="",
        )
        db.add(user)
    user.display_name = str(display_name)
    username = tg_user.get("username")
    if username is not None:
        user.telegram_username = str(username)
    photo = tg_user.get("photo_url")
    if photo is not None:
        user.avatar_url = str(photo)
    await db.commit()
    token = create_jwt(user.id)
    _set_auth_cookie(response, token)
    return {"token": token}


@router.post("/web-guest")
async def auth_web_guest(
    body: WebGuestRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> dict:
    user = User(
        telegram_id=None,
        telegram_username="",
        display_name=body.display_name,
        avatar_url="",
        email=body.email,
    )
    db.add(user)
    await db.commit()
    token = create_jwt(user.id)
    _set_auth_cookie(response, token)
    return {"token": token}


@router.post("/link-token")
async def post_link_token(
    user: User = Depends(get_current_user),
    redis_client: Redis = Depends(get_redis),
) -> dict:
    token = await create_link_token(redis_client, user.id)
    return {"link_token": token, "expires_in": LINK_TOKEN_TTL_SECONDS}


class RecoveryLinkRequest(BaseModel):
    room_code: str = Field(min_length=1, max_length=12)


@router.post("/recovery-link")
async def post_recovery_link(
    body: RecoveryLinkRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> dict:
    """Mint a one-shot recovery URL for a room the caller participates in
    (organizer OR participant — 403 not_participant otherwise, 404 for an
    unknown room). The token itself is the only secret: a random urlsafe
    string in Redis with a 90-day TTL, consumed atomically on redeem."""
    room = (
        await db.execute(select(Room).where(Room.code == body.room_code))
    ).scalar_one_or_none()
    if room is None:
        raise HTTPException(status_code=404, detail="room_not_found")
    is_participant = room.organizer_id == user.id or (
        await db.execute(
            select(Participant.id).where(
                Participant.room_id == room.id, Participant.user_id == user.id
            )
        )
    ).scalar_one_or_none() is not None
    if not is_participant:
        raise HTTPException(status_code=403, detail="not_participant")
    token = secrets.token_urlsafe(32)
    await redis_client.set(
        f"{_RECOVERY_KEY_PREFIX}{token}", str(user.id), ex=RECOVERY_LINK_TTL_SECONDS
    )
    settings = get_settings()
    return {
        "url": f"{settings.app_public_url}/r/{room.code}?rk={token}",
        "expires_in": RECOVERY_LINK_TTL_SECONDS,
    }


@router.get("/recovery/redeem")
async def redeem_recovery(
    rk: str,
    response: Response,
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> dict:
    """Consume a recovery token (NO auth — that is the point) and re-establish
    the HttpOnly session. Unknown/expired/already-used -> 404
    invalid_recovery_token; GETDEL makes double-redeem impossible."""
    key = f"{_RECOVERY_KEY_PREFIX}{rk}" if rk else ""
    value = await redis_client.getdel(key) if key else None
    if not value:
        raise HTTPException(status_code=404, detail="invalid_recovery_token")
    try:
        user_id = uuid.UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail="invalid_recovery_token") from None
    user = await db.get(User, user_id)
    if user is None:
        # The user row is gone but the token survived — treat as invalid.
        raise HTTPException(status_code=404, detail="invalid_recovery_token")
    token = create_jwt(user.id)
    _set_auth_cookie(response, token)
    return {"token": token}


@router.get("/me")
async def get_me(user: User = Depends(get_current_user)) -> dict:
    return _user_payload(user)


@router.patch("/me")
async def patch_me(
    body: UserUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(user, field, value)
    await db.commit()
    return _user_payload(user)
