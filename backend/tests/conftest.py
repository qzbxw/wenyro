"""Test fixtures: real PostgreSQL 16 (pgserver) + fakeredis override.

Environment variables are set BEFORE `app.main` is imported so that
pydantic-settings and the engine/redis singletons are built against test
infrastructure, never against developer-local services.
"""

import os
from collections.abc import AsyncIterator, Callable
from urllib.parse import parse_qs, urlparse

import fakeredis.aioredis
import pgserver
import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

os.environ.setdefault("JWT_SECRET", "test-secret-not-for-production-use")
os.environ.setdefault("MOCK_PAYMENTS", "true")
os.environ.setdefault("BOT_TOKEN", "123456:TESTBOT-TOKEN")
os.environ.setdefault("BOT_WEBHOOK_SECRET", "test-webhook-secret")
os.environ.setdefault("PAYMENT_WEBHOOK_SECRET", "test-payment-webhook-secret")


# --- Telegram bot guard ------------------------------------------------------
# The app must never touch Telegram from tests: an autouse fixture swaps the
# bot singleton for a recording stub (Bot subclass with a mocked, never
# connecting session) BEFORE every test, so lazy get_bot() can never construct
# a live client. Bot tests replace the stub again with their own instance.
from datetime import UTC, datetime  # noqa: E402
from itertools import count  # noqa: E402

from aiogram import Bot  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.methods import SendMessage  # noqa: E402
from aiogram.types import Chat, Message  # noqa: E402


class _NoNetworkSession(BaseSession):
    async def close(self) -> None:
        return None

    async def make_request(self, bot, method, timeout=None):
        raise AssertionError("no real Telegram request may be made in tests")

    async def stream_content(
        self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True
    ):
        raise AssertionError("no real Telegram request may be made in tests")
        yield b""


class StubBot(Bot):
    """Records every send; both the notify path (send_message) and the
    message.answer path (bot __call__ with a SendMessage method) are covered."""

    def __init__(self) -> None:
        super().__init__(token="123456:STUB", session=_NoNetworkSession())
        self.sent: list[dict] = []
        self._ids = count(1000)

    def _record(self, chat_id, text, reply_markup) -> Message:
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        )
        return Message(
            message_id=next(self._ids),
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="private"),
        )

    async def send_message(self, chat_id, text, **kwargs):
        return self._record(chat_id, text, kwargs.get("reply_markup"))

    async def __call__(self, method, request_timeout=None):
        if not isinstance(method, SendMessage):
            raise AssertionError(f"unexpected Telegram method: {type(method).__name__}")
        return self._record(
            method.chat_id, method.text, getattr(method, "reply_markup", None)
        )


@pytest.fixture(autouse=True)
def bot_stub() -> StubBot | None:
    """Every test runs with a stub bot installed; recordings reset per test."""
    from app.bot import dispatcher

    stub: StubBot | None = StubBot()
    dispatcher.set_bot(stub)
    yield stub
    dispatcher.set_bot(None)


@pytest.fixture(scope="session")
def database_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """PostgreSQL 16 over a unix socket via pgserver, rewritten for asyncpg.

    `postgresql://postgres:@/postgres?host=/tmp/x` does not survive
    SQLAlchemy's URL parser (empty host attr -> 127.0.0.1), but
    `postgresql+asyncpg://<user>@localhost/<db>?host=/tmp/x` does.
    """
    server = pgserver.get_server(tmp_path_factory.mktemp("wenyro-pg"))
    uri = server.get_uri()
    parsed = urlparse(uri)
    query = parse_qs(parsed.query)
    sockdir = query["host"][0]
    database = parsed.path.lstrip("/") or "postgres"
    user = parsed.username or "postgres"
    return f"postgresql+asyncpg://{user}@localhost/{database}?host={sockdir}"


@pytest.fixture(scope="session")
def _app(database_url: str):
    os.environ["DATABASE_URL"] = database_url
    os.environ["REDIS_URL"] = "redis://localhost:6379/0"  # overridden per-test
    from app.main import app as fastapi_app

    yield fastapi_app


@pytest.fixture
async def db_session(_app) -> AsyncIterator[AsyncSession]:
    """A real DB session from the app's own session factory."""
    from app.core.database import async_session_factory

    async with async_session_factory() as session:
        yield session


@pytest.fixture
async def fake_redis(_app) -> AsyncIterator[fakeredis.aioredis.FakeRedis]:
    from app.core.redis import get_redis

    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    _app.dependency_overrides[get_redis] = lambda: client
    yield client
    _app.dependency_overrides.pop(get_redis, None)
    await client.aclose()


@pytest.fixture
def client(_app) -> Callable[[], AsyncClient]:
    def make() -> AsyncClient:
        return AsyncClient(transport=ASGITransport(app=_app), base_url="http://test")

    return make


@pytest.fixture
async def redis_override(_app) -> Callable[[Redis | None], None]:
    from app.core.redis import get_redis

    def override(client: Redis | None) -> None:
        if client is None:
            _app.dependency_overrides.pop(get_redis, None)
        else:
            _app.dependency_overrides[get_redis] = lambda: client

    return override
