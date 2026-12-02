"""Billing endpoints (Stage 11, amended Stage 17): create-order and webhooks.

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
  provider asked for a payment URL and everything commits atomically.
  STAGE 17 CHANGE: a provider that cannot produce the payment form (cashera
  without CASHERA_API_KEY, or unreachable/failing) NO LONGER rolls back —
  the pending order row, the consumed promo use and the room state stay
  committed ("висящий" pending order for the compliance review; the
  operator reopens checkout after key activation), and the 200 response
  carries `provider_state: "not_configured" | "unavailable"` with
  `payment_url: null` plus order details (amount_rub, plan_code, room_code,
  email when known) for the status screen. A configured, healthy mock
  behaves exactly as before (payment_url present, no provider_state key).
  For cashera orders `provider_order_id = str(order.id)` so the webhook's
  external_id links back without a stored transaction uuid.
- POST /billing/webhook/{provider} — provider-authenticated, NOT
  JWT-authenticated (Stage 17: `verify_webhook_headers` over the request
  headers — mock keeps the raw-body X-Signature HMAC, cashera checks
  X-Api-Key + X-Secret constant-time; failure -> provider.auth_error_status
  (403 mock / 401 cashera)). Fail-closed on empty secrets. Idempotent: the
  order row is SELECT ... FOR UPDATE'd; an already-paid order short-circuits
  to {"status": "already_paid"} with zero side effects (no duplicate plan
  application, no duplicate notification). An `{"ignored": True}` parse
  result (cashera webhook.test / unknown event) answers
  {"status": "ignored"} BEFORE any order lookup or validation. Cashera
  payload amount/currency echoes (present = not None) are validated against
  order.amount_rub * 100 / "RUB"; mismatch -> 400 {"detail":
  "webhook_mismatch"} with no state change. "paid" transitions the order,
  upgrades the room (plan_code + max_participants from PLAN_LIMITS) and
  notifies the organizer — notification dispatched after commit, awaited,
  10s-capped (Stage 08 chat_bridge convention). "failed" -> order failed, no
  plan change. "refunded" is recorded for paid OR pending orders (paid_at
  kept, room plan NOT changed — downgrade-on-refund deferred), responds
  {"status": "refunded"}; a refund on an already-refunded order (or any
  later webhook on one) is a terminal idempotent no-op
  {"status": "already_refunded"} — refunded orders are never resurrected.

Zero-leak: signatures, api keys and secrets are never logged; parse errors
never echo the raw body.
"""

import logging
import math
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.rooms import get_optional_user
from app.core.config import get_settings
from app.core.database import async_session_factory, get_db
from app.core.security import get_current_user
from app.models.billing import Order, PromoCode
from app.models.room import Room
from app.models.user import User
from app.schemas.billing import CreateOrderRequest, PromoPreviewRequest
from app.services import notifier
from app.services.payments.base import (
    KNOWN_PROVIDERS,
    PLAN_LIMITS,
    PLAN_MAX_PARTICIPANTS,
    PLAN_PRICES,
    PaymentProvider,
    get_payment_provider,
)
from app.services.payments.cashera import CasheraNotConfigured, CasheraUnavailable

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
        # The structured detail carries the pending order id so the checkout
        # UI can cancel-and-retry in one click (Stage 17).
        raise HTTPException(
            status_code=409,
            detail={"code": "pending_order_exists", "order_id": str(pending)},
        )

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
    # create_payment reads order.room.code for the description: bind the
    # already-loaded room in memory (FK unchanged, no extra IO).
    order.room = room
    # Stage 17: cashera webhooks link via external_id = str(order.id) — the
    # transaction uuid is never stored. Mock keeps its random uuid hex body.
    if settings.payment_provider == "cashera":
        order.provider_order_id = str(order.id)
        await db.flush()
    provider = get_payment_provider(settings)
    provider_state: str | None = None
    try:
        payment_url = await provider.create_payment(order)
    except (CasheraNotConfigured, CasheraUnavailable) as err:
        # Stage 17 contract: the pending order (and the consumed promo use)
        # STAY COMMITTED — the payment form appears after the operator
        # activates the key and reopens checkout. No rollback, no 500.
        provider_state = (
            "not_configured"
            if isinstance(err, CasheraNotConfigured)
            else "unavailable"
        )
        payment_url = None
    if promo is not None:
        await _consume_promo(db, promo.code)
    await db.commit()
    if provider_state is not None:
        response: dict = {
            "order_id": str(order.id),
            "payment_url": None,
            "status": "pending",
            "provider_state": provider_state,
            "amount_rub": order.amount_rub,
            "plan_code": order.plan_code,
            "room_code": room.code,
        }
        if user.email:
            response["email"] = user.email
        return response
    return {
        "order_id": str(order.id),
        "payment_url": payment_url,
        "status": "pending",
    }


@router.post("/billing/orders/{order_id}/cancel")
async def cancel_order(
    order_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Cancel the caller's own PENDING order (Stage 17 checkout 409 flow:
    «Отменить и продолжить»). Paid/refunded/failed orders are NOT
    cancellable — 409 order_not_pending; foreign orders are 403 (ownership,
    not organizer-hood, is checked). A cancelled order becomes "failed" so
    the one-pending-per-room guard releases."""
    order = await db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="order_not_found")
    if order.user_id != user.id:
        raise HTTPException(status_code=403, detail="not_order_owner")
    if order.status != "pending":
        raise HTTPException(status_code=409, detail="order_not_pending")
    order.status = "failed"
    await db.commit()
    return {"status": "cancelled"}


@router.post("/billing/promo-preview")
async def promo_preview(
    body: PromoPreviewRequest,
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Public checkout preview (Stage 17): anonymous callers are allowed and
    NOTHING is ever consumed here (unlike create-order).

    - unknown plan_code -> 422 unknown_plan_code;
    - a room_code is accepted ONLY from an authenticated organizer: anonymous
      -> 401, unknown room -> 404 room_not_found, non-organizer -> 403
      not_organizer;
    - invalid/expired/maxed promo -> SOFT 200 {"valid": false, "reason":
      "promo_invalid"} (a red error on preview would be hostile — the buyer
      can simply erase the code);
    - valid -> {"valid": true, "amount_rub"}: current = the room's plan price
      when an organizer room is given, else 0 (a brand-new room); target =
      grant_plan when the promo grants one, else plan_code; charge =
      ceil((target - current) * (100 - discount) / 100), never negative (a
      same/lower target previews 0 — create-order still enforces its own
      already_have_plan / downgrade rules).
    """
    if body.plan_code not in PLAN_LIMITS:
        raise HTTPException(status_code=422, detail="unknown_plan_code")
    current_price = 0
    if body.room_code is not None:
        if user is None:
            raise HTTPException(status_code=401, detail="not_authenticated")
        room = (
            await db.execute(select(Room).where(Room.code == body.room_code))
        ).scalar_one_or_none()
        if room is None:
            raise HTTPException(status_code=404, detail="room_not_found")
        if room.organizer_id != user.id:
            raise HTTPException(status_code=403, detail="not_organizer")
        current_price = PLAN_PRICES[room.plan_code]
    target = body.plan_code
    discount = 0
    if body.promo_code:
        promo = await db.get(PromoCode, body.promo_code)
        now = datetime.now(UTC)
        if promo is not None and (
            promo.used_count >= promo.max_uses
            or (promo.expires_at is not None and promo.expires_at <= now)
        ):
            promo = None
        if promo is None:
            return {"valid": False, "reason": "promo_invalid"}
        discount = promo.discount_percent
        if promo.grant_plan is not None:
            target = promo.grant_plan
    target_price = PLAN_PRICES[target]
    charge = max(0, math.ceil((target_price - current_price) * (100 - discount) / 100))
    return {"valid": True, "amount_rub": charge}


@router.post("/billing/webhook/{provider}")
async def billing_webhook(
    provider: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict:
    if provider not in KNOWN_PROVIDERS:
        raise HTTPException(status_code=404, detail="unknown_provider")
    raw_body = await request.body()
    payment_provider: PaymentProvider = get_payment_provider(get_settings(), provider)
    # Fail-closed: no/invalid credentials -> provider's auth error status
    # (403 for body-HMAC dialects like mock, 401 for cashera's header keys),
    # nothing parsed or applied.
    if not payment_provider.verify_webhook_headers(request.headers, raw_body):
        raise HTTPException(
            status_code=payment_provider.auth_error_status, detail="invalid_signature"
        )
    try:
        payload = payment_provider.parse_webhook(raw_body)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid_webhook") from None
    if payload.get("ignored"):
        # Cashera webhook.test / unknown event types: acknowledged without
        # any order lookup or validation.
        return {"status": "ignored"}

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

    # Cashera echo validation (Stage 17): when the payload carries an
    # amount/currency (not None), each present field must match the order —
    # mismatch -> 400 with NO state change. Mock-dialect payloads carry
    # neither field and skip the check entirely.
    webhook_amount = payload.get("amount")
    webhook_currency = payload.get("currency")
    if (webhook_amount is not None and webhook_amount != order.amount_rub * 100) or (
        webhook_currency is not None and webhook_currency != "RUB"
    ):
        logger.warning(
            "webhook mismatch for order %s: amount=%r currency=%r",
            order.id,
            webhook_amount,
            webhook_currency,
        )
        raise HTTPException(status_code=400, detail="webhook_mismatch")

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
