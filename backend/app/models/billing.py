"""orders and promo_codes tables.

Financial records: orders.room_id and orders.user_id use RESTRICT — deleting a
room or user must not silently destroy payment history; explicit cleanup is
required instead.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, plan_code_check

if TYPE_CHECKING:
    from app.models.room import Room

order_status = Enum("pending", "paid", "failed", "refunded", name="order_status")


class Order(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(plan_code_check("orders"), name="ck_orders_plan_code"),
    )

    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.id", ondelete="RESTRICT"), index=True
    )
    # Read-only convenience for payment providers (description strings);
    # selectin-loaded so query-fetched orders always have it without extra
    # lazy IO (create_order assigns it in-memory for freshly built orders).
    room: Mapped["Room"] = relationship("Room", foreign_keys=[room_id], lazy="selectin")
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    plan_code: Mapped[str] = mapped_column(String(32))
    amount_rub: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(String(32))
    provider_order_id: Mapped[str] = mapped_column(String(128), unique=True)
    status: Mapped[str] = mapped_column(order_status, default="pending")
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PromoCode(Base):
    __tablename__ = "promo_codes"
    __table_args__ = (
        CheckConstraint(
            plan_code_check("promo_codes", "grant_plan"), name="ck_promo_codes_grant_plan"
        ),
        CheckConstraint(
            "discount_percent BETWEEN 0 AND 100", name="ck_promo_codes_discount_percent"
        ),
    )

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    discount_percent: Mapped[int] = mapped_column(Integer)
    grant_plan: Mapped[str | None] = mapped_column(String(32))
    max_uses: Mapped[int] = mapped_column(Integer)
    used_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
