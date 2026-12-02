"""Payment provider contract and the tariff matrix (Stage 11).

PLAN_LIMITS is the single source of truth for (price_rub, max_participants):
api/v1/rooms.py keeps its own max-participants-only map for the 402 tariff
gates (values are identical; billing owns the prices). All amounts are
STRICTLY integers — whole rubles, no kopéjki anywhere in the billing core.

Webhooks are provider-signed, NOT JWT-authenticated: the signature check is
the only authentication for POST /billing/webhook/{provider}. Everything is
fail-closed: an empty/unset secret means no signature ever verifies.
"""

import hmac
from abc import ABC, abstractmethod
from typing import Mapping

from app.core.config import Settings

# plan_code -> (price_rub, max_participants)
PLAN_LIMITS: dict[str, tuple[int, int]] = {
    "free": (0, 10),
    "cupid_plus": (249, 10),
    "team_25": (690, 25),
    "office_60": (1490, 60),
    "corp_unlimited": (3490, 500),
}
PLAN_PRICES: dict[str, int] = {code: price for code, (price, _) in PLAN_LIMITS.items()}
PLAN_MAX_PARTICIPANTS: dict[str, int] = {
    code: cap for code, (_, cap) in PLAN_LIMITS.items()
}

# Providers routable via POST /billing/webhook/{provider}; anything else is 404.
KNOWN_PROVIDERS: tuple[str, ...] = ("mock", "cashera")


class PaymentProvider(ABC):
    """One provider = one payment-URL source + one webhook dialect."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    #: HTTP status the webhook endpoint returns when header verification
    #: fails. Providers whose authentication failure must not look like the
    #: generic 403 signature failure override this (cashera -> 401).
    auth_error_status: int = 403

    @abstractmethod
    async def create_payment(self, order) -> str:
        """Return the payment_url for a pending Order."""

    @abstractmethod
    def verify_webhook_signature(self, raw_body: bytes, signature: str) -> bool:
        """True only when `signature` authenticates the RAW body. Fail-closed."""

    def verify_webhook_headers(
        self, headers: Mapping[str, str], raw_body: bytes
    ) -> bool:
        """Verify a webhook delivery from its headers (Stage 17).

        Default (mock and any HMAC-over-body provider): delegate to
        `verify_webhook_signature` with the X-Signature header — identical
        behavior to the pre-Stage-17 endpoint. Header-dialect providers
        (cashera: X-Api-Key + X-Secret) override this. Fail-closed.
        """
        return self.verify_webhook_signature(raw_body, headers.get("x-signature", ""))

    @abstractmethod
    def parse_webhook(self, raw_body: bytes) -> dict:
        """Extract {provider_order_id, status: 'paid'|'failed'|'refunded'}.

        Raises ValueError on a body that is not a parseable webhook payload.
        Never logs or embeds the raw body in the error (zero-leak).
        """


def verify_hmac_sha256_hex(
    raw_body: bytes, signature: str, secret: str
) -> bool:
    """Shared HMAC-SHA256-hex check (mock uses it verbatim; cashera will too
    once its real signature scheme is known). Empty secret -> False."""
    if not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, "sha256").hexdigest()
    return hmac.compare_digest(expected, signature or "")


def get_payment_provider(settings: Settings, name: str | None = None) -> PaymentProvider:
    """Provider factory. `name` selects explicitly (webhook route param);
    default is settings.payment_provider."""
    provider_name = (name or settings.payment_provider).lower()
    if provider_name == "cashera":
        from app.services.payments.cashera import CasheraProvider

        return CasheraProvider(settings)
    from app.services.payments.mock import MockProvider

    return MockProvider(settings)
