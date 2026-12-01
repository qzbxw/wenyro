"""Billing endpoints (Stage 11): create-order and provider webhooks.

Contract:
- POST /billing/create-order — organizer-only (403 otherwise, 401 unauth),
  upgrade-only charge math (`target_price - current_plan_price`), promo
  support (percent discount on the charge; grant_plan promos switch the
  target plan; lower/equal grants are rejected). One pending order per room
  at a time (409 pending_order_exists — the client resolves/cancels the old
  one first; the Stage 12/14 UI adds the cancel flow): the room row is
  SELECT ... FOR UPDATE'd before the guard, so plan/charge cannot go stale
  and concurrent create-orders serialize. Charge 0 (100% promo) pays
  the order immediately in the same transaction and applies the plan — no
  provider call, payment_url null. Otherwise the order is flushed, the
  provider asked for a payment URL and everything commits atomically; if the
  provider is not configured (CasheraNotConfigured) the transaction rolls
  back: NO order row, NO promo use consumed, 503 provider_not_configured.
- POST /billing/webhook/{provider} — provider-signed, NOT JWT-authenticated
  (the HMAC signature is the only authentication; providers post here
  directly). Signature check over the RAW body, fail -> 403. Idempotent: the
  order row is SELECT ... FOR UPDATE'd; an already-paid order short-circuits
  to {"status": "already_paid"} with zero side effects (no duplicate plan
  application, no duplicate notification). "paid" transitions the order,
  upgrades the room (plan_code + max_participants from PLAN_LIMITS) and
  notifies the organizer — notification dispatched after commit, awaited,
  10s-capped (Stage 08 chat_bridge convention). "failed" -> order failed, no
  plan change. "refunded" is recorded for paid OR pending orders (paid_at
  kept, room plan NOT changed — downgrade-on-refund deferred), responds
  {"status": "refunded"}; a refund on an already-refunded order (or any
  later webhook on one) is a terminal idempotent no-op
  {"status": "already_refunded"} — refunded orders are never resurrected.

Zero-leak: signatures and secrets are never logged; parse errors never echo
the raw body.
"""

import logging
import math
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import async_session_factory, get_db
from app.core.security import get_current_user
from app.models.billing import Order, PromoCode
from app.models.room import Room
from app.models.user import User
from app.schemas.billing import CreateOrderRequest
from app.services import notifier
from app.services.payments.base import (
    KNOWN_PROVIDERS,
    PLAN_LIMITS,
    PLAN_MAX_PARTICIPANTS,
    PLAN_PRICES,
    PaymentProvider,
    get_payment_provider,
)
from app.services.payments.cashera import CasheraNotConfigured

router = APIRouter(tags=["billing"])

logger = logging.getLogger(__name__)

# Same cap as chat_bridge/notifier: a hung notification leg must never stall
# the webhook response.
NOTIFY_TIMEOUT_SECONDS = 10.0


def _int_charge(charge: int, promo: PromoCode | None) -> int:
    if promo is None:
        return charge
    return math.ceil(charge * (100 - promo.discount_percent) / 100)


async def _consume_promo(db: AsyncSession, code: str) -> None:
    """Atomic used_count increment: succeeds only while used_count < max_uses,
    so two concurrent buyers cannot oversell the last use (422 retry-safe)."""
    result = await db.execute(
        update(PromoCode)
        .where(
            PromoCode.code == code,
            PromoCode.used_count < PromoCode.max_uses,
        )
        .values(used_count=PromoCode.used_count + 1)
    )
    if result.rowcount == 0:
        raise HTTPException(status_code=422, detail="promo_invalid")


def _apply_plan(room: Room, plan_code: str) -> None:
    room.plan_code = plan_code
    room.max_participants = PLAN_MAX_PARTICIPANTS[plan_code]


@router.post("/billing/create-order")
async def create_order(
    body: CreateOrderRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    settings = get_settings()
    # FOR UPDATE: the plan/charge inputs cannot go stale mid-transaction, and
    # concurrent create-orders for the same room serialize on this row lock.
    room = (
        await db.execute(
            select(Room).where(Room.code == body.room_code).with_for_update()
        )
    ).scalar_one_or_none()
    if room is None:
        raise HTTPException(status_code=404, detail="room_not_found")
    if room.organizer_id != user.id:
        raise HTTPException(status_code=403, detail="not_organizer")
    # One pending order per room at a time: the client must resolve/cancel
    # the previous one first (the Stage 12/14 UI adds the cancel flow).
    pending = (
        await db.execute(
            select(Order.id).where(
                Order.room_id == room.id, Order.status == "pending"
            )
        )
    ).scalar_one_or_none()
    if pending is not None:
        raise HTTPException(status_code=409, detail="pending_order_exists")

    target = body.plan_code
    if target not in PLAN_LIMITS:
        raise HTTPException(status_code=422, detail="unknown_plan_code")
    if PLAN_PRICES[target] == 0:
        raise HTTPException(status_code=422, detail="free_plan")

    promo: PromoCode | None = None
    if body.promo_code:
        promo = await db.get(PromoCode, body.promo_code)
        if promo is None:
            raise HTTPException(status_code=422, detail="promo_invalid")
        now = datetime.now(UTC)
        if promo.used_count >= promo.max_uses or (
            promo.expires_at is not None and promo.expires_at <= now
        ):
            raise HTTPException(status_code=422, detail="promo_invalid")

    # Grant-style promo switches the target plan entirely.
    if promo is not None and promo.grant_plan is not None:
        target = promo.grant_plan

    current_price = PLAN_PRICES[room.plan_code]
    target_price = PLAN_PRICES[target]
    if target_price < current_price:
        raise HTTPException(status_code=422, detail="downgrade_not_supported")
    if target_price == current_price:
        raise HTTPException(status_code=409, detail="already_have_plan")

    charge = _int_charge(target_price - current_price, promo)

    if charge == 0:
        # 100% promo: pay + apply the plan in the same transaction; the
        # provider is skipped entirely (payment_url null).
        order = Order(
            room_id=room.id,
            user_id=user.id,
            plan_code=target,
            amount_rub=0,
            provider="promo",
            provider_order_id=uuid.uuid4().hex,
            status="paid",
            paid_at=datetime.now(UTC),
        )
        db.add(order)
        _apply_plan(room, target)
        await _consume_promo(db, promo.code)
        await db.commit()
        return {
            "order_id": str(order.id),
            "payment_url": None,
            "status": "paid",
        }

    order = Order(
        room_id=room.id,
        user_id=user.id,
        plan_code=target,
        amount_rub=charge,
        provider=settings.payment_provider,
        provider_order_id=uuid.uuid4().hex,
        status="pending",
    )
    db.add(order)
    await db.flush()  # materialize order PK/provider_order_id for the provider
    provider = get_payment_provider(settings)
    try:
        payment_url = await provider.create_payment(order)
    except CasheraNotConfigured:
        # Clean rollback: no order row, no promo use consumed, no half-state.
        await db.rollback()
        raise HTTPException(
            status_code=503, detail="provider_not_configured"
        ) from None
    if promo is not None:
        await _consume_promo(db, promo.code)
    await db.commit()
    return {
        "order_id": str(order.id),
        "payment_url": payment_url,
        "status": "pending",
    }


@router.post("/billing/webhook/{provider}")
async def billing_webhook(
    provider: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    if provider not in KNOWN_PROVIDERS:
        raise HTTPException(status_code=404, detail="unknown_provider")
    raw_body = await request.body()
    signature = request.headers.get("X-Signature") or ""
    payment_provider: PaymentProvider = get_payment_provider(get_settings(), provider)
    # Fail-closed: no/invalid signature -> 403, nothing parsed or applied.
    if not payment_provider.verify_webhook_signature(raw_body, signature):
        raise HTTPException(status_code=403, detail="invalid_signature")
    try:
        payload = payment_provider.parse_webhook(raw_body)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_webhook") from None

    result = await db.execute(
        select(Order)
        .where(
            Order.provider_order_id == payload["provider_order_id"],
            Order.provider == provider,
        )
        .with_for_update()
    )
    order = result.scalar_one_or_none()
    if order is None:
        raise HTTPException(status_code=404, detail="order_not_found")

    if order.status == "paid" and payload["status"] != "refunded":
        # Idempotency for duplicate paid/failed deliveries: zero side
        # effects, no second notification. Commit releases the row lock.
        await db.commit()
        return {"status": "already_paid"}

    status = payload["status"]
    if order.status == "refunded":
        # Refunded is terminal: a repeated refund is an idempotent
        # already_refunded no-op, and later paid/failed callbacks must not
        # resurrect the order (money already returned).
        await db.commit()
        return {"status": "already_refunded"}
    if status == "refunded":
        # Refunds are recorded for paid OR pending orders; paid_at is kept
        # and the room plan intentionally stays (downgrade on refund is
        # deferred — TODO(billing): refund policy for paid rooms).
        order.status = "refunded"
        await db.commit()
        logger.info(
            "order %s refunded; plan %s stays on room %s (downgrade deferred)",
            order.provider_order_id,
            order.plan_code,
            order.room_id,
        )
        await _notify_organizer(
            order.id, "Заказ возвращён", f"Возврат по тарифу «{order.plan_code}»."
        )
        return {"status": "refunded"}
    if status == "paid":
        order.status = "paid"
        order.paid_at = datetime.now(UTC)
        room = (
            await db.execute(
                select(Room).where(Room.id == order.room_id).with_for_update()
            )
        ).scalar_one()
        _apply_plan(room, order.plan_code)
        await db.commit()
        await _notify_organizer(
            order.id,
            "Оплата прошла",
            f"Тариф «{order.plan_code}» активирован для комнаты «{room.title}».",
        )
        return {"status": "paid"}
    # "failed"
    order.status = "failed"
    await db.commit()
    return {"status": "failed"}


async def _notify_organizer(order_id: uuid.UUID, title: str, body: str) -> None:
    """Best-effort organizer notification, after commit, awaited and 10s-capped
    (chat_bridge convention — a hung Telegram leg must not stall the webhook).
    Opens its own short session: the request session is already closed."""
    try:
        await _do_notify_organizer(order_id, title, body)
    except TimeoutError:
        logger.warning("%s notification timed out for order %s", title, order_id)
    except Exception:
        logger.exception("%s notification failed for order %s", title, order_id)


async def _do_notify_organizer(order_id: uuid.UUID, title: str, body: str) -> None:
    async with async_session_factory() as db:
        order = await db.get(Order, order_id)
        if order is None:
            return
        room = await db.get(Room, order.room_id)
        if room is None:
            return
        await notifier.notify_user(
            db,
            order.user_id,
            title,
            body,
            f"/r/{room.code}",
        )
