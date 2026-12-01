"""Health endpoint: real PostgreSQL (pgserver) + fakeredis."""



async def test_health_ok(client, fake_redis) -> None:
    async with client() as ac:
        resp = await ac.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["db"] is True
    assert body["redis"] is True


async def test_health_redis_down_is_503(client, redis_override) -> None:
    class _DeadRedis:
        async def ping(self) -> None:
            raise ConnectionError("redis down")

    redis_override(_DeadRedis())  # type: ignore[arg-type]
    try:
        async with client() as ac:
            resp = await ac.get("/api/v1/health")
        assert resp.status_code == 503
        detail = resp.json()["detail"]
        assert detail["redis"] is False
    finally:
        redis_override(None)


async def test_db_select_one(db_session) -> None:
    from sqlalchemy import text

    result = await db_session.execute(text("SELECT 1"))
    assert result.scalar() == 1
