"""Browser Web Push endpoints (VAPID).

- GET /api/v1/push/vapid-key — public (no auth): `{"public_key": <key>}`.
  When VAPID is not configured the value is "" with 200: the frontend uses
  that to show the push-disabled state (documented contract).
- POST /api/v1/push/subscribe — authenticated. Body
  `{endpoint, keys: {p256dh, auth}}`; upserts `push_subscriptions` by the
  UNIQUE endpoint: a re-subscribe from the same user updates the keys, and a
  subscribe of an endpoint already owned by ANOTHER user rebinds it to the
  caller (documented choice: a browser endpoint belongs to the last user who
  subscribed from it; UNIQUE allows only one row). Both cases answer
  `{"status": "subscribed"}`. A concurrent race (two simultaneous claims of a
  free endpoint) is handled by catching the IntegrityError and completing the
  upsert — never a 500.
- DELETE /api/v1/push/subscribe — authenticated. Body `{endpoint}`: removes
  ONLY the caller's row with that endpoint; 404 when the caller has no such
  row (including when the endpoint belongs to somebody else).

The endpoint column is String(1024); longer bodies are rejected with 422 so a
push service URL can never overflow the column into a 500.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import get_current_user
from app.models.user import PushSubscription, User

router = APIRouter(prefix="/push", tags=["push"])

ENDPOINT_MAX_LEN = 1024  # = push_subscriptions.endpoint column width


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=1)
    auth: str = Field(min_length=1)


class SubscribeRequest(BaseModel):
    endpoint: str = Field(min_length=1, max_length=ENDPOINT_MAX_LEN)
    keys: PushKeys


class UnsubscribeRequest(BaseModel):
    endpoint: str = Field(min_length=1, max_length=ENDPOINT_MAX_LEN)


@router.get("/vapid-key")
async def get_vapid_key() -> dict:
    """Public: the frontend needs the VAPID key to subscribe; "" = disabled."""
    return {"public_key": get_settings().vapid_public_key}


@router.post("/subscribe")
async def subscribe(
    body: SubscribeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    row = (
        await db.execute(
            select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
        )
    ).scalar_one_or_none()
    if row is None:
        db.add(
            PushSubscription(
                user_id=user.id,
                endpoint=body.endpoint,
                p256dh=body.keys.p256dh,
                auth=body.keys.auth,
            )
        )
        try:
            await db.commit()
        except IntegrityError:
            # Lost a race against a concurrent subscribe of the same endpoint:
            # fall through to the rebind path, never a 500.
            await db.rollback()
            return await _rebind(db, user.id, body)
        return {"status": "subscribed"}
    row.user_id = user.id
    row.p256dh = body.keys.p256dh
    row.auth = body.keys.auth
    await db.commit()
    return {"status": "subscribed"}


async def _rebind(db: AsyncSession, user_id: uuid.UUID, body: SubscribeRequest) -> dict:
    row = (
        await db.execute(
            select(PushSubscription).where(PushSubscription.endpoint == body.endpoint)
        )
    ).scalar_one()
    row.user_id = user_id
    row.p256dh = body.keys.p256dh
    row.auth = body.keys.auth
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
    return {"status": "subscribed"}


@router.delete("/subscribe", status_code=status.HTTP_200_OK)
async def unsubscribe(
    body: UnsubscribeRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    result = await db.execute(
        delete(PushSubscription).where(
            PushSubscription.endpoint == body.endpoint,
            PushSubscription.user_id == user.id,
        )
    )
    await db.commit()
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="subscription_not_found")
    return {"status": "unsubscribed"}
