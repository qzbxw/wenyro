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

import pytest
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
    # Order of a different provider -> 404 (provider-order-id mismatch).
    resp = await _post_webhook(client, "cashera", payload)
    assert resp.status_code == 403  # fail-closed before lookup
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
    assert second.json() == {"detail": "pending_order_exists"}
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
# cashera skeleton


async def test_cashera_create_order_503_no_order_persisted(
    client, db_session, monkeypatch
):
    _patch_settings(monkeypatch, payment_provider="cashera")
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    promo = await _mk_promo(db_session, discount_percent=50)
    count_before = (
        await db_session.execute(
            select(func.count()).select_from(Order).where(Order.room_id == room.id)
        )
    ).scalar_one()
    resp = await _create_order(client, organizer, room, "team_25", promo)
    assert resp.status_code == 503, resp.text
    assert resp.json() == {"detail": "provider_not_configured"}
    count_after = (
        await db_session.execute(
            select(func.count()).select_from(Order).where(Order.room_id == room.id)
        )
    ).scalar_one()
    assert count_after == count_before == 0
    # Clean rollback: the promo use was NOT consumed.
    assert await _used_count(db_session, promo.code) == 0


async def test_cashera_webhook_fail_closed(client):
    resp = await _post_webhook(
        client, "cashera", {"provider_order_id": "x" * 32, "status": "paid"}
    )
    assert resp.status_code == 403


async def test_mock_payment_url_uses_app_public_url(client, db_session, monkeypatch):
    _patch_settings(monkeypatch, app_public_url="https://wenyro.example")
    organizer = await _guest(client)
    room = await _mk_room(client, organizer)
    await _set_room_plan(db_session, room, "cupid_plus")
    resp = await _create_order(client, organizer, room, "team_25")
    assert resp.json()["payment_url"].startswith(
        "https://wenyro.example/mock-pay/"
    )
