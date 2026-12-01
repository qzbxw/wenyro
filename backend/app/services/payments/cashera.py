"""Cashera provider skeleton (Stage 11): real interface, no real calls yet.

Everything that needs the actual Cashera API is marked TODO(CASHERA_API) and
raises `CasheraNotConfigured` before any HTTP request is ever made — the
billing endpoints translate that into 503 {"detail": "provider_not_configured"}
(never 500, never half-state). Webhook verification is fail-closed False
until the real Cashera signature scheme (documented HMAC-SHA256 hex header
X-Signature assumed for the shape) is confirmed with their support.
"""

import json
import logging

from app.models.billing import Order
from app.services.payments.base import PaymentProvider

logger = logging.getLogger(__name__)

CASHERA_BASE_URL = "https://api.cashera.cash/api/v1"
CASHERA_CREATE_PATH = "/payments"


class CasheraNotConfigured(Exception):
    """Raised instead of any real Cashera HTTP call until the integration
    is filled in (TODO(CASHERA_API) sites below)."""


class CasheraProvider(PaymentProvider):
    async def create_payment(self, order: Order) -> str:
        # Request shape for POST {CASHERA_BASE_URL}{CASHERA_CREATE_PATH}.
        # TODO(CASHERA_API): confirm field names with Cashera support
        # (amount currency/minor units, order id echo, success/fail URLs,
        # auth credentials header) and replace this mapping accordingly.
        request_body = {
            "amount": order.amount_rub,
            "currency": "RUB",
            "order_id": order.provider_order_id,
            "description": f"Wenyro tariff {order.plan_code}",
        }
        del request_body  # unused until the real call exists
        # TODO(CASHERA_API): send the request (headers, auth, signature of the
        # outgoing payload per Cashera docs), parse the response, extract the
        # hosted payment URL, and return it here.
        raise CasheraNotConfigured("cashera integration not implemented yet")

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool:
        # TODO(CASHERA_API): implement per the documented scheme (assumed:
        # HMAC-SHA256 hex of the raw body over a shared secret, header
        # X-Signature). Until then fail closed: nothing verifies.
        return False

    def parse_webhook(self, raw_body: bytes) -> dict:
        # Shape per the documented scheme (verify_webhook_signature must pass
        # before parse_webhook is ever reached). TODO(CASHERA_API): confirm
        # the exact field names of the real callback payload.
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise ValueError("malformed webhook payload") from err
        if not isinstance(data, dict):
            raise ValueError("malformed webhook payload")
        provider_order_id = data.get("provider_order_id")
        status = data.get("status")
        if not isinstance(provider_order_id, str) or not provider_order_id:
            raise ValueError("missing provider_order_id")
        if status not in ("paid", "failed", "refunded"):
            raise ValueError("unknown webhook status")
        return {"provider_order_id": provider_order_id, "status": status}
