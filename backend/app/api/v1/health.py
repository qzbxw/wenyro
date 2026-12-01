from fastapi import APIRouter, Depends, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.redis import get_redis

router = APIRouter()


async def _db_ready(db: AsyncSession) -> bool:
    try:
        await db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 - any DB failure must not crash the endpoint
        return False
    return True


async def _redis_ready(client: Redis) -> bool:
    try:
        await client.ping()
    except Exception:  # noqa: BLE001
        return False
    return True


@router.get("/health")
async def health(
    db: AsyncSession = Depends(get_db),
    redis_client: Redis = Depends(get_redis),
) -> dict:
    db_ok = await _db_ready(db)
    redis_ok = await _redis_ready(redis_client)
    if db_ok and redis_ok:
        return {"status": "ok", "db": True, "redis": True}
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"status": "degraded", "db": db_ok, "redis": redis_ok},
    )
