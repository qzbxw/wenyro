"""Request schemas for the billing stage (Stage 11).

Responses are hand-built dicts in app/api/v1/billing.py (exact key sets).
"""

from pydantic import BaseModel, Field


class CreateOrderRequest(BaseModel):
    room_code: str = Field(min_length=1, max_length=12)
    plan_code: str = Field(min_length=1, max_length=32)
    promo_code: str | None = Field(default=None, min_length=1, max_length=32)


class PromoPreviewRequest(BaseModel):
    """POST /billing/promo-preview body (Stage 17 public checkout)."""

    plan_code: str = Field(min_length=1, max_length=32)
    promo_code: str | None = Field(default=None, min_length=1, max_length=32)
    room_code: str | None = Field(default=None, min_length=1, max_length=12)
