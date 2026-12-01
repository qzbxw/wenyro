"""Declarative base and shared model building blocks.

PK strategy: UUIDv4 generated client-side (`default=uuid.uuid4`) — chosen over
`server_default=gen_random_uuid()` for portability across the whole codebase and
consistency: every table uses the same client-side default, no pgcrypto
extension dependency.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Tariff matrix plan codes (global constraint). Enforced by named CHECK
# constraints in rooms, orders and promo_codes (see models), not by a PG enum,
# so adding a tariff later is plain DDL-free data change.
PLAN_CODES: tuple[str, ...] = (
    "free",
    "cupid_plus",
    "team_25",
    "office_60",
    "corp_unlimited",
)


def plan_code_check(table: str, column: str = "plan_code") -> str:
    """SQL fragment for a CHECK constraining a plan-code column to PLAN_CODES."""
    values = ", ".join(f"'{code}'" for code in PLAN_CODES)
    return f"{column} IN ({values})"


class Base(DeclarativeBase):
    pass


class UUIDPrimaryKeyMixin:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
