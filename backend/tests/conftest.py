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
