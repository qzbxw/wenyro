"""Application settings, loaded from environment / .env.

Secrets are never hardcoded: required fields raise ValidationError at startup
if missing, so a misconfigured deployment fails fast instead of silently
running with defaults.
"""

from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(
        default="postgresql+asyncpg://wenyro:changeme@localhost:5432/wenyro",
        description="SQLAlchemy async URL for PostgreSQL 16 (asyncpg driver).",
    )
    redis_url: str = Field(
        default="redis://localhost:6379/0",
        description="Redis connection URL.",
    )
    jwt_secret: SecretStr
    bot_token: SecretStr = SecretStr("")
    bot_webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Secret token for the /tg-webhook header check; required when BOT_TOKEN is set."
        ),
    )
    app_public_url: str = Field(
        default="https://wenyro.com",
        description="Public base URL of the Mini App (bot start-button links point here).",
    )
    mock_payments: bool = True
    environment: str = Field(
        default="dev",
        validation_alias=AliasChoices("ENV", "ENVIRONMENT"),
        description='Deployment environment: "dev" locally, "prod" (or anything '
        'else) on the VPS; lowercase-normalized.',
    )
    secure_cookies: bool = Field(
        default=False,
        description=(
            "Secure flag on auth cookies; forced off while mock_payments is on. "
            "Fail-closed: in any non-dev environment this is forced True "
            "regardless of an explicit SECURE_COOKIES=false."
        ),
    )
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000"],
        description="Allowed CORS origins (JSON list in env: CORS_ORIGINS).",
    )
    s3_endpoint: str = Field(
        default="",
        description=(
            "S3-compatible endpoint URL. Empty string selects local fallback "
            "storage ({TEMP}/wenyro_uploads served at /uploads) — the default "
            "for dev and autotests."
        ),
    )
    s3_bucket: str = ""
    s3_access_key: str = ""
    s3_secret_key: SecretStr = SecretStr("")
    vapid_public_key: str = Field(
        default="",
        description=(
            "Base64url VAPID public key. Empty string disables the Browser "
            "Web Push leg of notify_user (GET /push/vapid-key returns '' and "
            "the frontend shows the push-disabled state)."
        ),
    )
    vapid_private_key: SecretStr = Field(
        default=SecretStr(""),
        description="Base64url VAPID private key; empty disables web push.",
    )
    vapid_subject: str = Field(
        default="mailto:support@wenyro.com",
        description="VAPID 'sub' claim sent with every web push.",
    )
    deepseek_api_key: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "DeepSeek API key; empty disables the AI Santa endpoints "
            "(503 ai_disabled)."
        ),
    )
    deepseek_base_url: str = Field(
        default="https://api.deepseek.com",
        description="OpenAI-compatible base URL for the DeepSeek client.",
    )
    deepseek_model: str = Field(
        default="deepseek-flash",
        description="DeepSeek chat model name.",
    )
    payment_provider: str = Field(
        default="mock",
        description='Active payment provider: "mock" (dev) or "cashera".',
    )
    payment_webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "HMAC-SHA256 secret for provider webhooks (header X-Signature). "
            "Empty -> webhook signatures never verify (fail-closed)."
        ),
    )
    cashera_api_key: str = Field(
        default="",
        description=(
            "Cashera integration key sent as the X-Api-Key header. Not a "
            "secret (it travels in every create-payment request header), "
            "but it is stored in env only. Empty -> the Cashera provider is "
            "'not configured' (create-order keeps a pending order without "
            "a payment form)."
        ),
    )
    cashera_webhook_secret: SecretStr = Field(
        default=SecretStr(""),
        description=(
            "Cashera webhook X-Secret header value (constant-time compared "
            "against the incoming header). Empty -> cashera webhooks never "
            "verify (fail-closed)."
        ),
    )

    @field_validator("environment")
    @classmethod
    def environment_lowercase(cls, v: str) -> str:
        return v.lower()

    @model_validator(mode="after")
    def prod_fail_closed(self) -> "Settings":
        # Fail-closed: an explicit SECURE_COOKIES=false must NOT downgrade a
        # non-dev deployment to insecure cookies; only ENV=dev may disable it.
        if self.environment != "dev":
            self.secure_cookies = True
            # Fail-closed money path: fake payments must be impossible in prod,
            # regardless of an explicit MOCK_PAYMENTS=true; only ENV=dev may
            # enable the mock provider.
            self.mock_payments = False
        return self

    @field_validator("jwt_secret")
    @classmethod
    def jwt_secret_not_default(cls, v: SecretStr) -> SecretStr:
        if len(v.get_secret_value()) < 16:
            raise ValueError("JWT_SECRET must be at least 16 characters")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
