"""Mock payment provider (Stage 11): in-app fake checkout + signed webhooks.

create_payment never touches the network: the "checkout" is a frontend page
(`<app_public_url>/mock-pay/<provider_order_id>`). Webhook verification is
HMAC-SHA256 hex of the RAW body under settings.payment_webhook_secret
(header X-Signature); an empty secret fails closed — no signature verifies.
"""

import json

from app.models.billing import Order
from app.services.payments.base import (
    PaymentProvider,
    verify_hmac_sha256_hex,
)

SIGNATURE_HEADER = "X-Signature"


class MockProvider(PaymentProvider):
    async def create_payment(self, order: Order) -> str:
        return f"{self.settings.app_public_url}/mock-pay/{order.provider_order_id}"

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool:
        secret = self.settings.payment_webhook_secret.get_secret_value()
        return verify_hmac_sha256_hex(raw_body, signature, secret)

    def parse_webhook(self, raw_body: bytes) -> dict:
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
