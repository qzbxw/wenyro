"""Wishlist endpoints (Stage 06): upload-image, parse-url, CRUD.

Status-code contract:
- 413 upload > 5 MiB; 415 non-image / wrong type; both raised by
  app.services.storage so malformed bytes can never become 500.
- 422 body-level validation (title-or-url rule, bad scheme for parse-url).
- 404 for missing rooms/items and (not 403) for non-participants and
  non-owners — the rooms-stage no-enumeration pattern.
- parse-url NEVER 500s: every failure is a 200 {"parsed": false, "reason": ...}.

The OG fetch transport is a dependency (get_og_transport) so tests can inject
an httpx.MockTransport — no outbound network in CI.
"""

import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.room import Participant, Room
from app.models.user import User
from app.models.wishlist import WishlistItem
from app.schemas.wishlist import ParseUrlRequest, WishlistItemCreate, WishlistItemPatch
from app.services import og_parser, storage

router = APIRouter(tags=["wishlist"])


def get_og_transport() -> httpx.AsyncBaseTransport | None:
    """httpx transport for the OG parser; overridable with MockTransport in tests."""
    return None


async def _room_or_404(db: AsyncSession, code: str) -> Room:
    room = (
        await db.execute(select(Room).where(Room.code == code))
    ).scalar_one_or_none()
    if room is None:
        raise HTTPException(status_code=404, detail="room_not_found")
    return room


async def _participant_or_404(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    participant = (
        await db.execute(
            select(Participant).where(
                Participant.room_id == room_id, Participant.user_id == user_id
            )
        )
    ).scalar_one_or_none()
    if participant is None:
        raise HTTPException(status_code=404, detail="not_a_participant")


async def _own_item_or_404(
    db: AsyncSession, item_id: uuid.UUID, user: User
) -> WishlistItem:
    item = await db.get(WishlistItem, item_id)
    if item is None or item.user_id != user.id:
        # Missing AND foreign items are indistinguishable: no enumeration.
        raise HTTPException(status_code=404, detail="item_not_found")
    return item


def _item_card(item: WishlistItem) -> dict:
    return {
        "item_id": str(item.id),
        "room_id": str(item.room_id) if item.room_id else None,
        "title": item.title,
        "url": item.url,
        "price_rub": item.price_rub,
        "image_url": item.image_url,
        "comment": item.comment,
        "sort_order": item.sort_order,
        "created_at": item.created_at.isoformat(),
    }


@router.post("/wishlist/upload-image")
async def upload_image(
    file: UploadFile,
    user: User = Depends(get_current_user),
) -> dict:
    # The early body guard lives in the ASGI middleware (app/main.py,
    # UploadSizeLimitMiddleware), which buffers/counts the body itself before
    # the app runs. This streaming read is the second layer: it enforces the
    # exact 5 MiB file limit (the middleware threshold includes slack for
    # multipart overhead) and caps endpoint memory.
    content = bytearray()
    while True:
        chunk = await file.read(64 * 1024)
        if not chunk:
            break
        content += chunk
        if len(content) > storage.MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="file_too_large")
    url = storage.save_upload(bytes(content), file.content_type, file.filename)
    return {"url": url}


@router.post("/wishlist/parse-url")
async def parse_url(
    body: ParseUrlRequest,
    user: User = Depends(get_current_user),
    transport: Annotated[
        httpx.AsyncBaseTransport | None, Depends(get_og_transport)
    ] = None,
) -> dict:
    return await og_parser.parse_url(str(body.url), transport=transport)


@router.get("/wishlist")
async def list_wishlist(
    room_code: str | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Personal list, or — with ?room_code= — the caller's own items in that room.

    room_code branches stay in one filtered query (no N+1). Empty or invalid
    room_code is a lookup like any other: unknown code / non-participant -> 404
    (rooms-stage no-enumeration pattern). Same item serializer and ordering as
    the personal list.
    """
    stmt = select(WishlistItem).where(WishlistItem.user_id == user.id)
    if room_code is not None:
        room = await _room_or_404(db, room_code)
        await _participant_or_404(db, room.id, user.id)
        stmt = stmt.where(WishlistItem.room_id == room.id)
    else:
        stmt = stmt.where(WishlistItem.room_id.is_(None))
    items = (
        await db.execute(
            stmt.order_by(
                WishlistItem.sort_order, WishlistItem.created_at, WishlistItem.id
            )
        )
    ).scalars().all()
    return {"items": [_item_card(item) for item in items]}


@router.post("/wishlist", status_code=201)
async def create_wishlist_item(
    body: WishlistItemCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room_id = None
    if body.room_code is not None:
        room = await _room_or_404(db, body.room_code)
        await _participant_or_404(db, room.id, user.id)
        room_id = room.id
    item = WishlistItem(
        user_id=user.id,
        room_id=room_id,
        title=(
            body.title.strip()
            if body.title
            else (body.url or "")[:200]  # url doubles as title; column is 200
        ),
        url=body.url,
        price_rub=body.price_rub,
        image_url=body.image_url,
        comment=body.comment,
        sort_order=body.sort_order,
    )
    db.add(item)
    await db.commit()
    return _item_card(item)


@router.patch("/wishlist/{item_id}")
async def patch_wishlist_item(
    item_id: uuid.UUID,
    body: WishlistItemPatch,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    item = await _own_item_or_404(db, item_id, user)
    updates = body.model_dump(exclude_unset=True)
    if "title" in updates and updates["title"] is not None:
        updates["title"] = updates["title"].strip()
    for field, value in updates.items():
        setattr(item, field, value)
    await db.commit()
    return _item_card(item)


@router.delete("/wishlist/{item_id}")
async def delete_wishlist_item(
    item_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    item = await _own_item_or_404(db, item_id, user)
    await db.delete(item)
    await db.commit()
    return {"deleted": True}
