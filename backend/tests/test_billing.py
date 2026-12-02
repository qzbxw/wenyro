"""Stage 11 tests: billing core, promo codes, idempotent webhooks.

Zero real network: the MockProvider never calls out; the Cashera provider
raises CasheraNotConfigured before any HTTP. Webhooks are signed with the
real HMAC-SHA256 hex of the raw body under PAYMENT_WEBHOOK_SECRET (set in
conftest before app import). Promo rows are seeded directly via the DB.
"""

import asyncio
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import func, select

from app.models.billing import Order, PromoCode
from app.models.room import Room

_seq = iter(f"{i:04d}" for i in range(10000))


@pytest.fixture(scope="module", autouse=True)
async def _billing_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    import app.models  # noqa: F401
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


def _settings():
    from app.core.config import get_settings

    return get_settings()


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _guest(client, name: str | None = None) -> str:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/web-guest",
            json={"display_name": name or f"Guest {next(_seq)}"},
        )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def _mk_room(client, token: str) -> Room:
    """Free room via the API (organizer = the token's user), reloaded with a
    fresh session so tests see committed state."""
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/rooms",
            headers=_h(token),
            json={"title": f"Room {next(_seq)}", "draw_mode": "honest"},
        )
    assert resp.status_code == 201, resp.text
    code = resp.json()["code"]
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        return await _room_by_code(db, code)


async def _room_by_code(db, code: str) -> Room:
    room = (await db.execute(select(Room).where(Room.code == code))).scalar_one()
    return room


async def _set_room_plan(db_session, room: Room, plan_code: str) -> None:
    """Paid-plan rooms for tests are created via the API (free) and upgraded
    directly in the DB — there is no paid purchase endpoint path in tests."""
    from app.services.payments.base import PLAN_MAX_PARTICIPANTS

    db_room = await _room_by_code(db_session, room.code)
    db_room.plan_code = plan_code
    db_room.max_participants = PLAN_MAX_PARTICIPANTS[plan_code]
    await db_session.commit()
    await db_session.refresh(db_room)
    return db_room


async def _mk_promo(
    db_session,
    *,
    discount_percent: int = 0,
    grant_plan: str | None = None,
    max_uses: int = 10,
    used_count: int = 0,
    expires_at: datetime | None = None,
) -> PromoCode:
    promo = PromoCode(
        code=f"PROMO{next(_seq)}",
        discount_percent=discount_percent,
        grant_plan=grant_plan,
        max_uses=max_uses,
        used_count=used_count,
        expires_at=expires_at,
    )
    db_session.add(promo)
    await db_session.commit()
    await db_session.refresh(promo)
    return promo


async def _used_count(db, code: str) -> int:
    """Fresh-read promo used_count (identity-map .get() can be stale)."""
    return (
        await db.execute(
            select(PromoCode.used_count).where(PromoCode.code == code)
        )
    ).scalar_one()


def _sign(raw: bytes) -> str:
    secret = _settings().payment_webhook_secret.get_secret_value()
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


async def _post_webhook(client, provider: str, payload: dict, *, sign: bool = True):
    raw = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if sign:
        headers["X-Signature"] = _sign(raw)
    async with client() as ac:
        return await ac.post(
            f"/api/v1/billing/webhook/{provider}", content=raw, headers=headers
        )


async def _create_order(client, token: str, room: Room, plan: str, promo=None):
    async with client() as ac:
        return await ac.post(
            "/api/v1/billing/create-order",
            headers=_h(token),
            json={
                "room_code": room.code,
                "plan_code": plan,
                "promo_code": promo.code if promo else None,
            },
        )


def _notify_recorder(monkeypatch, calls: list[dict]) -> None:
    """Record notify_user calls at the billing import site."""

    async def fake(db, user_id, title, body, url="/"):
        calls.append(
            {"user_id": user_id, "title": title, "body": body, "url": url}
        )

    import app.api.v1.billing as billing_mod

    monkeypatch.setattr(billing_mod.notifier, "notify_user", fake)


def _patch_settings(monkeypatch, **values):
    s = _settings()
    for key, value in values.items():
        monkeypatch.setattr(s, key, value)


# ---------------------------------------------------------------------------
# create-order: validation and charge math


async def test_create_order_happy_path(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert set(data) == {"order_id", "payment_url", "status"}
    assert data["status"] == "pending"
    assert "/mock-pay/" in data["payment_url"]
    order = await db_session.get(Order, uuid.UUID(data["order_id"]))
    assert order.status == "pending"
    assert order.amount_rub == 441  # 690 - 249
    assert order.provider == "mock"
    assert order.plan_code == "team_25"
    assert order.user_id == room.organizer_id


async def test_create_order_not_organizer_and_unauthenticated(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    other = await _guest(client)
    resp = await _create_order(client, other, room, "team_25")
    assert resp.status_code == 403
    resp = await _create_order(client, other, room, "cupid_plus")
    assert resp.status_code == 403
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/billing/create-order",
            json={"room_code": room.code, "plan_code": "cupid_plus"},
        )
    assert resp.status_code == 401


async def test_create_order_free_target_and_unknown_plan(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    resp = await _create_order(client, organizer, room, "free")
    assert resp.status_code == 422
    assert resp.json() == {"detail": "free_plan"}
    resp = await _create_order(client, organizer, room, "not_a_plan")
    assert resp.status_code == 422
    assert resp.json() == {"detail": "unknown_plan_code"}


async def test_create_order_downgrade_and_equal(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "team_25")
    resp = await _create_order(client, organizer, room, "cupid_plus")
    assert resp.status_code == 422
    assert resp.json() == {"detail": "downgrade_not_supported"}
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.status_code == 409


async def test_upgrade_chain(client, db_session):
    # free -> cupid_plus = 249; office_60 -> corp_unlimited = 2000.
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    resp = await _create_order(client, organizer, room, "cupid_plus")
    assert resp.status_code == 200
    assert (
        await db_session.get(Order, uuid.UUID(resp.json()["order_id"]))
    ).amount_rub == 249

    room2 = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room2, "office_60")
    resp = await _create_order(client, organizer, room2, "corp_unlimited")
    assert resp.status_code == 200
    assert (
        await db_session.get(Order, uuid.UUID(resp.json()["order_id"]))
    ).amount_rub == 2000


# ---------------------------------------------------------------------------
# promo codes


async def test_promo_50_percent_rounds_up(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    promo = await _mk_promo(db_session, discount_percent=50)
    resp = await _create_order(client, organizer, room, "team_25", promo)
    assert resp.status_code == 200, resp.text
    order = await db_session.get(Order, uuid.UUID(resp.json()["order_id"]))
    assert order.amount_rub == 221  # ceil(441 * 50 / 100)
    assert order.status == "pending"
    assert await _used_count(db_session, promo.code) == 1


async def test_promo_100_percent_pays_immediately(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    promo = await _mk_promo(db_session, discount_percent=100)
    resp = await _create_order(client, organizer, room, "team_25", promo)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "paid"
    assert data["payment_url"] is None
    order = await db_session.get(Order, uuid.UUID(data["order_id"]))
    assert order.status == "paid"
    assert order.amount_rub == 0
    assert order.paid_at is not None
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"
    assert db_room.max_participants == 25
    assert await _used_count(db_session, promo.code) == 1


async def test_promo_expired_and_maxed_and_unknown(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    expired = await _mk_promo(
        db_session, discount_percent=50, expires_at=datetime.now(UTC) - timedelta(hours=1)
    )
    resp = await _create_order(client, organizer, room, "team_25", expired)
    assert resp.status_code == 422
    assert resp.json() == {"detail": "promo_invalid"}
    maxed = await _mk_promo(db_session, discount_percent=50, max_uses=3, used_count=3)
    resp = await _create_order(client, organizer, room, "team_25", maxed)
    assert resp.status_code == 422
    assert resp.json() == {"detail": "promo_invalid"}
    resp = await _create_order(
        client, organizer, room, "team_25", PromoCode(code="NOSUCH")
    )
    assert resp.status_code == 422


async def test_promo_grant_plan(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    # 100% grant promo on a free room: target = team_25, charge 0 -> instant.
    promo = await _mk_promo(
        db_session, discount_percent=100, grant_plan="team_25"
    )
    resp = await _create_order(client, organizer, room, "cupid_plus", promo)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "paid"
    order = await db_session.get(Order, uuid.UUID(data["order_id"]))
    assert order.plan_code == "team_25"
    assert order.amount_rub == 0
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"

    # Grant of a lower plan than current -> 422.
    room2 = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room2, "team_25")
    lower = await _mk_promo(db_session, discount_percent=50, grant_plan="cupid_plus")
    resp = await _create_order(client, organizer, room2, "office_60", lower)
    assert resp.status_code == 422
    assert resp.json() == {"detail": "downgrade_not_supported"}


# ---------------------------------------------------------------------------
# webhooks


async def _mk_pending_order(db_session, room: Room, plan: str, amount: int) -> Order:
    order = Order(
        room_id=room.id,
        user_id=room.organizer_id,
        plan_code=plan,
        amount_rub=amount,
        provider="mock",
        provider_order_id=uuid.uuid4().hex,
        status="pending",
    )
    db_session.add(order)
    await db_session.commit()
    await db_session.refresh(order)
    return order


async def test_webhook_paid_upgrades_room_and_notifies(client, db_session, monkeypatch):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_pending_order(db_session, room, "team_25", 441)
    calls: list[dict] = []
    _notify_recorder(monkeypatch, calls)

    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "paid"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "paid"}
    await db_session.refresh(order)
    assert order.status == "paid"
    assert order.paid_at is not None
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"
    assert db_room.max_participants == 25  # cupid_plus 10 -> team_25 25
    assert len(calls) == 1
    assert calls[0]["user_id"] == room.organizer_id
    assert calls[0]["title"] == "Оплата прошла"

    # Second identical webhook: 200 already_paid, ZERO side effects.
    paid_at = order.paid_at
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "paid"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "already_paid"}
    await db_session.refresh(order)
    assert order.paid_at == paid_at
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"
    assert db_room.max_participants == 25
    assert len(calls) == 1  # no duplicate notification


async def test_webhook_signature_and_routing_failures(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    order = await _mk_pending_order(db_session, room, "team_25", 441)
    payload = {"provider_order_id": order.provider_order_id, "status": "paid"}

    # No signature header at all -> 403.
    resp = await _post_webhook(client, "mock", payload, sign=False)
    assert resp.status_code == 403
    # Wrong signature -> 403.
    raw = json.dumps(payload).encode("utf-8")
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/billing/webhook/mock",
            content=raw,
            headers={"X-Signature": "0" * 64},
        )
    assert resp.status_code == 403
    # Unknown provider route -> 404.
    resp = await _post_webhook(client, "stripe", payload)
    assert resp.status_code == 404
    # Unknown provider_order_id -> 404.
    resp = await _post_webhook(client, "mock", {"provider_order_id": "x" * 32, "status": "paid"})
    assert resp.status_code == 404
    # Order of a different provider -> provider mismatch (cashera answers
    # 401 for its header-dialect auth failure before any lookup).
    resp = await _post_webhook(client, "cashera", payload)
    assert resp.status_code == 401  # fail-closed before lookup
    order.provider = "other"
    await db_session.commit()
    resp = await _post_webhook(client, "mock", payload)
    assert resp.status_code == 404
    order.provider = "mock"
    await db_session.commit()


async def test_webhook_failed_leaves_plan(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_pending_order(db_session, room, "team_25", 441)
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "failed"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "failed"}
    await db_session.refresh(order)
    assert order.status == "failed"
    assert order.paid_at is None
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "cupid_plus"
    assert db_room.max_participants == 10


# ---------------------------------------------------------------------------
# refunds (fix round 1, ruling I-1)


async def test_webhook_refund_on_pending(client, db_session, monkeypatch):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_pending_order(db_session, room, "team_25", 441)
    calls: list[dict] = []
    _notify_recorder(monkeypatch, calls)
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "refunded"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "refunded"}
    await db_session.refresh(order)
    assert order.status == "refunded"
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "cupid_plus"
    assert db_room.max_participants == 10
    assert len(calls) == 1
    assert calls[0]["title"] == "Заказ возвращён"


async def test_webhook_refund_on_paid_records_and_keeps_plan(
    client, db_session, monkeypatch
):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_pending_order(db_session, room, "team_25", 441)
    calls: list[dict] = []
    _notify_recorder(monkeypatch, calls)
    # Pay first.
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "paid"}
    )
    assert resp.json() == {"status": "paid"}
    await db_session.refresh(order)
    paid_at = order.paid_at
    # Then refund: the paid gate must NOT swallow it.
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "refunded"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "refunded"}
    await db_session.refresh(order)
    assert order.status == "refunded"
    assert order.paid_at == paid_at  # kept
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"  # plan stays (no downgrade)
    assert db_room.max_participants == 25
    titles = [c["title"] for c in calls]
    assert titles == ["Оплата прошла", "Заказ возвращён"]

    # Double refund: idempotent no-op, no duplicate notification.
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "refunded"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "already_refunded"}
    assert len(calls) == 2
    # A later paid callback cannot resurrect a refunded order.
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "paid"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "already_refunded"}
    await db_session.refresh(order)
    assert order.status == "refunded"
    assert len(calls) == 2


async def test_webhook_failed_after_paid_still_noop(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    order = await _mk_pending_order(db_session, room, "team_25", 441)
    for status in ("paid", "failed"):
        resp = await _post_webhook(
            client, "mock", {"provider_order_id": order.provider_order_id, "status": status}
        )
        assert resp.status_code == 200
        if status == "paid":
            assert resp.json() == {"status": "paid"}
        else:
            assert resp.json() == {"status": "already_paid"}
    await db_session.refresh(order)
    assert order.status == "paid"


# ---------------------------------------------------------------------------
# single-pending-order guard + FOR UPDATE staleness (fix round 1, ruling I-2)


async def test_second_create_order_409_until_paid(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    first = await _create_order(client, organizer, room, "team_25")
    assert first.status_code == 200
    second = await _create_order(client, organizer, room, "office_60")
    assert second.status_code == 409
    body = second.json()["detail"]
    assert body["code"] == "pending_order_exists"
    assert body["order_id"] == first.json()["order_id"]
    # After the first order's webhook pays, no pending is left -> new order OK.
    order = await db_session.get(Order, uuid.UUID(first.json()["order_id"]))
    resp = await _post_webhook(
        client, "mock", {"provider_order_id": order.provider_order_id, "status": "paid"}
    )
    assert resp.json() == {"status": "paid"}
    third = await _create_order(client, organizer, room, "office_60")
    assert third.status_code == 200, third.text
    pending = (
        await db_session.execute(
            select(func.count())
            .select_from(Order)
            .where(Order.room_id == room.id, Order.status == "pending")
        )
    ).scalar_one()
    assert pending == 1


async def test_parallel_create_orders_single_pending(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    results = await asyncio.gather(
        _create_order(client, organizer, room, "team_25"),
        _create_order(client, organizer, room, "office_60"),
    )
    statuses = sorted(r.status_code for r in results)
    # Exactly one order created, the other serialized into a 409.
    assert statuses == [200, 409]
    pending_ids = (
        await db_session.execute(
            select(Order.id).where(Order.room_id == room.id, Order.status == "pending")
        )
    ).scalars().all()
    assert len(pending_ids) == 1
    assert str(pending_ids[0]) in {r.json()["order_id"] for r in results if r.status_code == 200}


# ---------------------------------------------------------------------------
# cashera: Stage 17 contract (pending order survives an unconfigured/unavailable
# provider)


async def test_cashera_create_order_not_configured_keeps_pending(
    client, db_session, monkeypatch
):
    _patch_settings(monkeypatch, payment_provider="cashera", cashera_api_key="")
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    promo = await _mk_promo(db_session, discount_percent=50)
    resp = await _create_order(client, organizer, room, "team_25", promo)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["payment_url"] is None
    assert data["status"] == "pending"
    assert data["provider_state"] == "not_configured"
    assert data["amount_rub"] == 221  # ceil(441 * 50 / 100)
    assert data["plan_code"] == "team_25"
    assert data["room_code"] == room.code
    order = await db_session.get(Order, uuid.UUID(data["order_id"]))
    assert order is not None
    assert order.status == "pending"
    assert order.provider == "cashera"
    assert order.provider_order_id == str(order.id)
    # The promo use IS consumed (the order exists).
    assert await _used_count(db_session, promo.code) == 1
    # One pending order per room still applies: a retry is a 409.
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "pending_order_exists"
    assert resp.json()["detail"]["order_id"] == data["order_id"]


async def test_cancel_order_releases_pending_guard(client, db_session, monkeypatch):
    _patch_settings(monkeypatch, payment_provider="cashera", cashera_api_key="")
    organizer = await _guest(client)
    other = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    first = await _create_order(client, organizer, room, "team_25")
    order_id = first.json()["order_id"]
    # A stranger cannot cancel someone else's order.
    async with client() as ac:
        resp = await ac.post(
            f"/api/v1/billing/orders/{order_id}/cancel", headers=_h(other)
        )
    assert resp.status_code == 403
    assert resp.json() == {"detail": "not_order_owner"}
    # The owner cancels -> the guard releases and a new order can be created.
    async with client() as ac:
        resp = await ac.post(
            f"/api/v1/billing/orders/{order_id}/cancel", headers=_h(organizer)
        )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "cancelled"}
    order = await db_session.get(Order, uuid.UUID(order_id))
    assert order.status == "failed"
    second = await _create_order(client, organizer, room, "team_25")
    assert second.status_code == 200, second.text
    # A paid/refunded/failed order cannot be cancelled again.
    async with client() as ac:
        resp = await ac.post(
            f"/api/v1/billing/orders/{order_id}/cancel", headers=_h(organizer)
        )
    assert resp.status_code == 409
    assert resp.json() == {"detail": "order_not_pending"}


async def test_cashera_create_order_unavailable_keeps_pending(
    client, db_session, monkeypatch
):
    _patch_settings(
        monkeypatch,
        payment_provider="cashera",
        cashera_api_key="test-key",
        app_public_url="https://wenyro.com",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    _mock_cashera_transport(monkeypatch, handler)
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["payment_url"] is None
    assert data["provider_state"] == "unavailable"
    assert data["status"] == "pending"
    order = await db_session.get(Order, uuid.UUID(data["order_id"]))
    assert order.status == "pending"
    assert order.provider_order_id == str(order.id)


def _mock_cashera_transport(monkeypatch, handler) -> list[httpx.Request]:
    """Point CasheraProvider at an httpx.MockTransport; records requests."""
    requests: list[httpx.Request] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def build(self):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(recording_handler), timeout=15.0
        )

    import app.services.payments.cashera as cashera_mod

    monkeypatch.setattr(cashera_mod.CasheraProvider, "_build_client", build)
    return requests


async def test_cashera_create_payment_request_shape_and_url(
    client, db_session, monkeypatch
):
    _patch_settings(
        monkeypatch,
        payment_provider="cashera",
        cashera_api_key="test-key",
        app_public_url="https://wenyro.com",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json={"payment_url": "https://pay.cashera.cash/t/abc", "uuid": "u1"}
        )

    requests = _mock_cashera_transport(monkeypatch, handler)
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.status_code == 200, resp.text
    assert resp.json()["payment_url"] == "https://pay.cashera.cash/t/abc"
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == (
        "https://api.cashera.cash/api/v1/integration/transactions"
    )
    assert request.headers["x-api-key"] == "test-key"
    body = json.loads(request.content)
    order = (
        await db_session.execute(select(Order).where(Order.room_id == room.id))
    ).scalar_one()
    assert body["amount"] == 441 * 100  # kopecks
    assert body["currency"] == "RUB"
    assert body["external_id"] == str(order.id)
    assert body["callback_url"] == "https://wenyro.com/api/v1/billing/webhook/cashera"
    assert "Wenyro" in body["description"] and room.code in body["description"]
    assert "payment_method" not in body


async def test_cashera_create_payment_500_is_unavailable(
    client, db_session, monkeypatch
):
    _patch_settings(monkeypatch, payment_provider="cashera", cashera_api_key="k")
    _mock_cashera_transport(
        monkeypatch, lambda request: httpx.Response(500, json={"error": "x"})
    )
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.status_code == 200, resp.text
    assert resp.json()["provider_state"] == "unavailable"
    order = (
        await db_session.execute(select(Order).where(Order.room_id == room.id))
    ).scalar_one()
    assert order.status == "pending"


# ---------------------------------------------------------------------------
# cashera webhook dialect (Stage 17): X-Api-Key + X-Secret headers


def _cashera_headers(*, api_key="k", secret="s") -> dict:
    headers = {"Content-Type": "application/json"}
    if api_key is not None:
        headers["X-Api-Key"] = api_key
    if secret is not None:
        headers["X-Secret"] = secret
    return headers


async def _post_cashera_webhook(client, payload: dict, **headers) -> object:
    async with client() as ac:
        return await ac.post(
            "/api/v1/billing/webhook/cashera",
            content=json.dumps(payload).encode("utf-8"),
            headers=_cashera_headers(**headers),
        )


async def _mk_cashera_pending_order(db_session, room: Room, plan: str, amount: int):
    order = Order(
        room_id=room.id,
        user_id=room.organizer_id,
        plan_code=plan,
        amount_rub=amount,
        provider="cashera",
        provider_order_id=str(uuid.uuid4()),
        status="pending",
    )
    db_session.add(order)
    await db_session.commit()
    await db_session.refresh(order)
    return order


async def test_cashera_webhook_headers_required(client, db_session, monkeypatch):
    _patch_settings(
        monkeypatch, cashera_api_key="k", cashera_webhook_secret=SecretStr("s")
    )
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    order = await _mk_cashera_pending_order(db_session, room, "team_25", 441)
    payload = {
        "event": "transaction.paid",
        "status": "paid",
        "external_id": order.provider_order_id,
        "amount": 441 * 100,
        "currency": "RUB",
    }
    # Correct headers -> processed.
    resp = await _post_cashera_webhook(client, payload)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "paid"}
    await db_session.refresh(order)
    assert order.status == "paid"
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"

    # Wrong X-Secret -> 401 (cashera dialect), state unchanged.
    await db_session.refresh(order)
    order.status = "pending"
    await db_session.commit()
    resp = await _post_cashera_webhook(client, payload, secret="wrong")
    assert resp.status_code == 401
    # Wrong X-Api-Key -> 401.
    resp = await _post_cashera_webhook(client, payload, api_key="wrong")
    assert resp.status_code == 401
    # Missing headers -> 401.
    resp = await _post_cashera_webhook(client, payload, api_key=None, secret=None)
    assert resp.status_code == 401
    await db_session.refresh(order)
    assert order.status == "pending"


async def test_cashera_webhook_empty_config_fail_closed(client, monkeypatch):
    _patch_settings(monkeypatch, cashera_api_key="", cashera_webhook_secret=SecretStr(""))
    resp = await _post_cashera_webhook(
        client,
        {"status": "paid", "external_id": "x", "amount": 1, "currency": "RUB"},
        api_key="k",
        secret="s",
    )
    assert resp.status_code == 401


async def test_cashera_webhook_test_and_unknown_events_ignored(
    client, db_session, monkeypatch
):
    _patch_settings(
        monkeypatch, cashera_api_key="k", cashera_webhook_secret=SecretStr("s")
    )
    # webhook.test: ignored WITHOUT any order lookup (no order exists at all).
    resp = await _post_cashera_webhook(client, {"event": "webhook.test"})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ignored"}
    # Unknown event type: ignored too.
    resp = await _post_cashera_webhook(
        client, {"event": "something.else", "external_id": "x"}
    )
    assert resp.status_code == 200
    assert resp.json() == {"status": "ignored"}


async def test_cashera_webhook_amount_currency_validation(
    client, db_session, monkeypatch
):
    _patch_settings(
        monkeypatch, cashera_api_key="k", cashera_webhook_secret=SecretStr("s")
    )
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_cashera_pending_order(db_session, room, "team_25", 441)

    def payload(amount=441 * 100, currency="RUB"):
        return {
            "event": "transaction.paid",
            "status": "paid",
            "external_id": order.provider_order_id,
            "amount": amount,
            "currency": currency,
        }

    # Wrong amount -> 400 webhook_mismatch, no state change.
    resp = await _post_cashera_webhook(client, payload(amount=100))
    assert resp.status_code == 400
    assert resp.json() == {"detail": "webhook_mismatch"}
    await db_session.refresh(order)
    assert order.status == "pending"
    # Wrong currency -> 400.
    resp = await _post_cashera_webhook(client, payload(currency="KZT"))
    assert resp.status_code == 400
    await db_session.refresh(order)
    assert order.status == "pending"
    # Correct -> paid.
    resp = await _post_cashera_webhook(client, payload())
    assert resp.status_code == 200
    assert resp.json() == {"status": "paid"}
    await db_session.refresh(order)
    assert order.status == "paid"
    # Duplicate paid -> already_paid.
    resp = await _post_cashera_webhook(client, payload())
    assert resp.status_code == 200
    assert resp.json() == {"status": "already_paid"}


async def test_cashera_webhook_expired_then_paid_activates(
    client, db_session, monkeypatch
):
    _patch_settings(
        monkeypatch, cashera_api_key="k", cashera_webhook_secret=SecretStr("s")
    )
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_cashera_pending_order(db_session, room, "team_25", 441)

    def payload(status: str):
        return {
            "event": f"transaction.{status}",
            "status": status,
            "external_id": order.provider_order_id,
            "amount": 441 * 100,
            "currency": "RUB",
        }

    resp = await _post_cashera_webhook(client, payload("expired"))
    assert resp.status_code == 200
    assert resp.json() == {"status": "failed"}
    await db_session.refresh(order)
    assert order.status == "failed"
    # A later paid delivery after an expiry is VALID and activates the tariff.
    resp = await _post_cashera_webhook(client, payload("paid"))
    assert resp.status_code == 200
    assert resp.json() == {"status": "paid"}
    await db_session.refresh(order)
    assert order.status == "paid"
    db_room = await _room_by_code(db_session, room.code)
    assert db_room.plan_code == "team_25"


async def test_cashera_webhook_refund_flow(client, db_session, monkeypatch):
    _patch_settings(
        monkeypatch, cashera_api_key="k", cashera_webhook_secret=SecretStr("s")
    )
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    order = await _mk_cashera_pending_order(db_session, room, "team_25", 441)

    def payload(status: str):
        return {
            "event": f"transaction.{status}",
            "status": status,
            "external_id": order.provider_order_id,
        }

    resp = await _post_cashera_webhook(client, payload("refunded"))
    assert resp.status_code == 200
    assert resp.json() == {"status": "refunded"}
    await db_session.refresh(order)
    assert order.status == "refunded"
    # Refunded is terminal: a later paid cannot resurrect it.
    resp = await _post_cashera_webhook(client, payload("paid"))
    assert resp.status_code == 200
    assert resp.json() == {"status": "already_refunded"}
    await db_session.refresh(order)
    assert order.status == "refunded"


# ---------------------------------------------------------------------------
# promo-preview (Stage 17): soft-200 public preview, nothing consumed


async def _post_promo_preview(client, token: str | None, body: dict):
    async with client() as ac:
        headers = _h(token) if token else {}
        return await ac.post("/api/v1/billing/promo-preview", json=body, headers=headers)


async def test_promo_preview_anonymous_full_price(client, db_session):
    resp = await _post_promo_preview(client, None, {"plan_code": "team_25"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"valid": True, "amount_rub": 690}


async def test_promo_preview_unknown_plan_422(client):
    resp = await _post_promo_preview(client, None, {"plan_code": "not_a_plan"})
    assert resp.status_code == 422
    assert resp.json() == {"detail": "unknown_plan_code"}


async def test_promo_preview_invalid_promo_is_soft_200(client, db_session):
    for body in (
        {"plan_code": "team_25", "promo_code": "NOSUCH"},
        {"plan_code": "free"},
    ):
        resp = await _post_promo_preview(client, None, body)
        assert resp.status_code == 200, resp.text
    organizer = await _guest(client)
    await _mk_room(client, organizer)
    expired = await _mk_promo(
        db_session, discount_percent=50, expires_at=datetime.now(UTC) - timedelta(hours=1)
    )
    resp = await _post_promo_preview(
        client, None, {"plan_code": "team_25", "promo_code": expired.code}
    )
    assert resp.status_code == 200
    assert resp.json() == {"valid": False, "reason": "promo_invalid"}
    maxed = await _mk_promo(db_session, discount_percent=50, max_uses=1, used_count=1)
    resp = await _post_promo_preview(
        client, None, {"plan_code": "team_25", "promo_code": maxed.code}
    )
    assert resp.json() == {"valid": False, "reason": "promo_invalid"}
    # Nothing was consumed by previewing.
    assert await _used_count(db_session, maxed.code) == 1


async def test_promo_preview_organizer_room_topup(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    # Free-plan room: target 690 from a free room = full 690? No — the room is
    # on cupid_plus (249): top-up = 690 - 249 = 441.
    resp = await _post_promo_preview(
        client, organizer, {"plan_code": "team_25", "room_code": room.code}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"valid": True, "amount_rub": 441}
    # With a 50% promo on the top-up.
    promo = await _mk_promo(db_session, discount_percent=50)
    resp = await _post_promo_preview(
        client,
        organizer,
        {"plan_code": "team_25", "room_code": room.code, "promo_code": promo.code},
    )
    assert resp.json() == {"valid": True, "amount_rub": 221}


async def test_promo_preview_grant_plan(client, db_session):
    organizer = await _guest(client)
    await _mk_room(client, organizer)
    promo = await _mk_promo(db_session, discount_percent=30, grant_plan="office_60")
    resp = await _post_promo_preview(
        client, organizer, {"plan_code": "team_25", "promo_code": promo.code}
    )
    assert resp.json() == {"valid": True, "amount_rub": 1043}  # ceil(1490*0.7)
    # 100% discount -> 0.
    full = await _mk_promo(db_session, discount_percent=100)
    resp = await _post_promo_preview(
        client, None, {"plan_code": "cupid_plus", "promo_code": full.code}
    )
    assert resp.json() == {"valid": True, "amount_rub": 0}


async def test_promo_preview_room_acl(client, db_session):
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    other = await _guest(client)
    # Anonymous with a room_code -> 401 (fixed contract).
    resp = await _post_promo_preview(
        client, None, {"plan_code": "team_25", "room_code": room.code}
    )
    assert resp.status_code == 401
    # Unknown room -> 404.
    resp = await _post_promo_preview(
        client, organizer, {"plan_code": "team_25", "room_code": "XXXXXXXX"}
    )
    assert resp.status_code == 404
    assert resp.json() == {"detail": "room_not_found"}
    # Non-organizer -> 403.
    resp = await _post_promo_preview(
        client, other, {"plan_code": "team_25", "room_code": room.code}
    )
    assert resp.status_code == 403
    assert resp.json() == {"detail": "not_organizer"}


# ---------------------------------------------------------------------------
# cashera skeleton


async def test_mock_payment_url_uses_app_public_url(client, db_session, monkeypatch):
    _patch_settings(monkeypatch, app_public_url="https://wenyro.example")
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.json()["payment_url"].startswith(
        "https://wenyro.example/mock-pay/"
    )
