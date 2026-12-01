"""Redis client accessor.

`get_redis` is a plain function used as a FastAPI dependency, so tests can
replace it via `app.dependency_overrides[get_redis] = lambda: FakeRedis(...)`.
The client is created lazily so importing the module never opens a connection.
"""

from redis.asyncio import Redis

from app.core.config import get_settings

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(
            get_settings().redis_url,
            decode_responses=True,
        )
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None
