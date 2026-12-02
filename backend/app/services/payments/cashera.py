"""Cashera provider (Stage 17): the real adapter per docs.cashera.cash.

create_payment POSTs to `{CASHERA_BASE_URL}{CASHERA_CREATE_PATH}` with the
X-Api-Key header; the hosted payment form (СБП / QR / SberPay / T-Pay / МИР)
comes back as `payment_url` in the 2xx JSON. `payment_method` is NOT sent —
Cashera shows its own general form. Network/HTTP failures raise
`CasheraUnavailable`; an empty CASHERA_API_KEY raises `CasheraNotConfigured`
before any HTTP happens (billing.py keeps the pending order in both cases —
Stage 17 contract: the order row survives, payment happens after activation).

Webhooks are header-authenticated (X-Api-Key + X-Secret, both mandatory,
constant-time compared, fail-closed on empty config) and carry the event
dialect: `event: "webhook.test"` and unknown/missing event types answer
`{"ignored": True}` (200 {"status": "ignored"}) WITHOUT touching orders;
payment events are mapped paid -> "paid",
expired/canceled/cancelled/failed -> "failed", refunded -> "refunded" and
must carry `external_id` (the Wenyro order id we sent as external_id — the
provider_order_id lookup key). Optional amount/currency echo fields are
validated by billing.py against order.amount_rub * 100 / "RUB".

Zero-leak: the api key and X-Secret are never logged; webhook parse errors
never echo the raw body.
"""

import hmac
import json
import logging
from typing import Mapping

import httpx

from app.models.billing import Order
from app.services.payments.base import PaymentProvider

logger = logging.getLogger(__name__)

CASHERA_BASE_URL = "https://api.cashera.cash/api/v1"
CASHERA_CREATE_PATH = "/integration/transactions"
CASHERA_TIMEOUT_SECONDS = 15.0

PLAN_LABELS: dict[str, str] = {
    "free": "Бесплатный",
    "cupid_plus": "Cupid+",
    "team_25": "Команда",
    "office_60": "Офис",
    "corp_unlimited": "Корпорация",
}

# Provider event/status value -> billing status (parse_webhook).
_CASHERA_STATUS_MAP: dict[str, str] = {
    "paid": "paid",
    "expired": "failed",
    "canceled": "failed",
    "cancelled": "failed",
    "failed": "failed",
    "refunded": "refunded",
}


class CasheraNotConfigured(Exception):
    """CASHERA_API_KEY is empty — no payment form can ever be created."""


class CasheraUnavailable(Exception):
    """Cashera answered with a non-2xx / unparsable body, or the network
    failed/timed out. billing.py keeps the pending order (provider_state
    'unavailable') instead of rolling it back (Stage 17 contract)."""


class CasheraProvider(PaymentProvider):
    #: Cashera auth failures are reported as 401, not the generic 403.
    auth_error_status = 401

    def _build_client(self) -> httpx.AsyncClient:
        """Isolated for tests (httpx.MockTransport injection)."""
        return httpx.AsyncClient(timeout=CASHERA_TIMEOUT_SECONDS)

    async def create_payment(self, order: Order) -> str:
        api_key = self.settings.cashera_api_key
        if not api_key:
            raise CasheraNotConfigured("cashera api key is not configured")
        request_body = {
            # Kopecks: Cashera expects minor units (amount * 100).
            "amount": order.amount_rub * 100,
            "currency": "RUB",
            "external_id": str(order.id),
            "description": (
                f"Wenyro: тариф {PLAN_LABELS.get(order.plan_code, order.plan_code)}"
                f" для комнаты {order.room.code}"
            ),
            "callback_url": (
                f"{self.settings.app_public_url}/api/v1/billing/webhook/cashera"
            ),
        }
        try:
            async with self._build_client() as http:
                response = await http.post(
                    f"{CASHERA_BASE_URL}{CASHERA_CREATE_PATH}",
                    headers={
                        "X-Api-Key": api_key,
                        "Content-Type": "application/json",
                    },
                    json=request_body,
                )
        except httpx.HTTPError:
            logger.warning(
                "cashera create_payment network failure for order %s", order.id
            )
            raise CasheraUnavailable("cashera request failed") from None
        if not 200 <= response.status_code < 300:
            logger.warning(
                "cashera create_payment HTTP %s for order %s",
                response.status_code,
                order.id,
            )
            raise CasheraUnavailable("cashera returned a non-2xx status")
        try:
            data = response.json()
        except ValueError:
            logger.warning("cashera create_payment sent a non-JSON body (order %s)", order.id)
            raise CasheraUnavailable("cashera sent an unparsable response") from None
        payment_url = data.get("payment_url") if isinstance(data, dict) else None
        if not isinstance(payment_url, str) or not payment_url:
            logger.warning(
                "cashera create_payment response without payment_url (order %s)",
                order.id,
            )
            raise CasheraUnavailable("cashera response has no payment_url")
        # The transaction uuid (if present) is logged WITHOUT secrets and not
        # stored: webhooks link back via external_id = str(order.id).
        if isinstance(data.get("uuid"), str):
            logger.info("cashera transaction uuid %s", data["uuid"])
        return payment_url

    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool:
        # The Cashera dialect authenticates via headers (X-Api-Key + X-Secret),
        # not a body HMAC — the legacy X-Signature path stays fail-closed.
        return False

    def verify_webhook_headers(
        self, headers: Mapping[str, str], raw_body: bytes
    ) -> bool:
        api_key = self.settings.cashera_api_key
        secret = self.settings.cashera_webhook_secret.get_secret_value()
        # Fail-closed: an empty configured key/secret means nothing verifies.
        if not api_key or not secret:
            return False
        return hmac.compare_digest(
            api_key, headers.get("x-api-key", "")
        ) and hmac.compare_digest(secret, headers.get("x-secret", ""))

    def parse_webhook(self, raw_body: bytes) -> dict:
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise ValueError("malformed webhook payload") from err
        if not isinstance(data, dict):
            raise ValueError("malformed webhook payload")
        event = data.get("event")
        if event == "webhook.test":
            # Connectivity probe: short-circuit before any order lookup.
            return {"ignored": True}
        # The payment status may arrive as `status` or, in its absence, as the
        # event type itself; anything unknown/missing is ignored, not an error.
        status_raw = data.get("status")
        if not isinstance(status_raw, str) or not status_raw:
            status_raw = event if isinstance(event, str) else ""
        status = _CASHERA_STATUS_MAP.get(status_raw.lower()) if status_raw else None
        if status is None:
            return {"ignored": True}
        external_id = data.get("external_id")
        if not isinstance(external_id, str) or not external_id:
            raise ValueError("missing external_id")
        payload: dict = {"provider_order_id": external_id, "status": status}
        # Optional echo fields — billing.py validates them against the order
        # when present (mock-dialect payloads carry neither and skip checks).
        amount = data.get("amount")
        currency = data.get("currency")
        if amount is not None or currency is not None:
            payload["amount"] = amount
            payload["currency"] = currency
        return payload
