"""Stage 10 tests: AI Santa (DeepSeek client, rate limits, Ozon/WB links).

Zero real network: DeepSeek is an httpx.MockTransport installed as
`ai_concierge.DEFAULT_TRANSPORT` (the transport seam of build_client);
Redis is fakeredis via the conftest override, so rate-limit counters are
assertable directly on the client.
"""

import itertools
import json
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, update

import app.services.ai_concierge as ai_concierge
from app.models.room import Room

_seq = itertools.count()

IDEA_KEYS = {
    "title",
    "why_fits",
    "estimated_price_rub",
    "search_query",
    "ozon_url",
    "wb_url",
}
CYRILLIC_ENCODED = "%D0%BD%D0%B0%D1%83%D1%88%D0%BD%D0%B8%D0%BA%D0%B8"

BODY = {
    "recipient_profile": "Коллега-аналитик, любит настолки и специи",
    "interests": ["настолки", "кофе", "походы"],
    "budget_min": 500,
    "budget_max": 3000,
}


@pytest.fixture(scope="module", autouse=True)
async def _ai_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    import app.models  # noqa: F401
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


def _settings():
    from app.core.config import get_settings

    return get_settings()


def _today() -> str:
    return datetime.now(UTC).strftime("%Y%m%d")


def _valid_ideas() -> list[dict]:
    queries = ["наушники", "термокружка", "плед", "поваренная книга", "ароматическая свеча"]
    return [
        {
            "title": f"Идея {i}",
            "why_fits": f"Подходит получателю №{i}",
            "estimated_price_rub": 500 * i,
            "search_query": query,
        }
        for i, query in enumerate(queries, 1)
    ]


def _ds_payload(ideas: list[dict] | None = None, content: str | None = None) -> dict:
    if content is None:
        content = json.dumps({"ideas": ideas or _valid_ideas()}, ensure_ascii=False)
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def _install_transport(monkeypatch, handler) -> list[httpx.Request]:
    calls: list[httpx.Request] = []

    def wrapping(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    monkeypatch.setattr(
        ai_concierge, "DEFAULT_TRANSPORT", httpx.MockTransport(wrapping)
    )
    return calls


def _ok_handler(monkeypatch, ideas: list[dict] | None = None, content: str | None = None):
    payload = _ds_payload(ideas=ideas, content=content)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload, request=request)

    return _install_transport(monkeypatch, handler)


@pytest.fixture
def deepseek_key(monkeypatch) -> str:
    monkeypatch.setattr(_settings(), "deepseek_api_key", SecretStr("test-key-123"))
    return "test-key-123"


def _xff(ip: str) -> dict:
    return {"X-Forwarded-For": ip}


async def _suggest(client, ip: str = "203.0.113.9", body: dict | None = None):
    async with client() as ac:
        return await ac.post("/api/v1/ai/suggest", json=body or BODY, headers=_xff(ip))


# --- 1. public suggest: 200, URLs built server-side, DeepSeek body ------------


async def test_public_suggest_200_server_built_urls(
    client, fake_redis, deepseek_key, monkeypatch
) -> None:
    calls = _ok_handler(monkeypatch)
    resp = await _suggest(client)
    assert resp.status_code == 200, resp.text
    ideas = resp.json()["ideas"]
    assert len(ideas) == 5
    for idea in ideas:
        assert set(idea) == IDEA_KEYS
    naush = next(i for i in ideas if i["search_query"] == "наушники")
    assert naush["ozon_url"] == (
        "https://www.ozon.ru/search/?text=" + CYRILLIC_ENCODED
    )
    assert naush["wb_url"] == (
        "https://www.wildberries.ru/catalog/0/search.aspx?search=" + CYRILLIC_ENCODED
    )
    kot = next(i for i in ideas if i["search_query"] == "поваренная книга")
    assert kot["ozon_url"] == "https://www.ozon.ru/search/?" + urlencode(
        {"text": "поваренная книга"}
    )

    sent = json.loads(calls[0].read())
    assert sent["model"] == "deepseek-flash"
    assert sent["response_format"] == {"type": "json_object"}
    assert sent["max_tokens"] == 3000
    assert len(sent["messages"]) == 2
    assert sent["messages"][0]["role"] == "system"
    assert "JSON" in sent["messages"][0]["content"]
    assert sent["messages"][1]["role"] == "user"
    assert BODY["recipient_profile"] in sent["messages"][1]["content"]
    assert "настолки" in sent["messages"][1]["content"]
    assert "500" in sent["messages"][1]["content"]
    assert calls[0].headers["Authorization"] == f"Bearer {deepseek_key}"

    key = f"ai:ip:203.0.113.9:{_today()}"
    assert await fake_redis.get(key) == "1"
    assert await fake_redis.ttl(key) == ai_concierge.COUNTER_TTL_SECONDS


async def test_public_suggest_model_urls_overwritten(client, deepseek_key, monkeypatch) -> None:
    ideas = _valid_ideas()
    for idea in ideas:
        idea["ozon_url"] = "https://evil.example/phish"
        idea["wb_url"] = "https://evil.example/phish"
    _ok_handler(monkeypatch, ideas=ideas)
    resp = await _suggest(client)
    assert resp.status_code == 200, resp.text
    for idea in resp.json()["ideas"]:
        assert idea["ozon_url"] == (
            "https://www.ozon.ru/search/?" + urlencode({"text": idea["search_query"]})
        )
        assert "evil.example" not in idea["ozon_url"]
        assert idea["wb_url"] == (
            "https://www.wildberries.ru/catalog/0/search.aspx?"
            + urlencode({"search": idea["search_query"]})
        )


# --- 2. rate limits -----------------------------------------------------------


async def test_public_429_on_fourth_call_per_ip(
    client, fake_redis, deepseek_key, monkeypatch
) -> None:
    _ok_handler(monkeypatch)
    for _ in range(3):
        resp = await _suggest(client, ip="198.51.100.7")
        assert resp.status_code == 200, resp.text
    key = f"ai:ip:198.51.100.7:{_today()}"
    assert await fake_redis.get(key) == "3"

    fourth = await _suggest(client, ip="198.51.100.7")
    assert fourth.status_code == 429, fourth.text
    body = fourth.json()
    assert body["detail"] == "rate_limited"
    assert body["limit"] == 3
    assert isinstance(body["retry_after_seconds"], int) and body["retry_after_seconds"] > 0
    assert fourth.headers["Retry-After"] == str(body["retry_after_seconds"])
    # The 429 call still bumped the counter (attempt consumed).
    assert await fake_redis.get(key) == "4"

    # A different IP has its own counter.
    other = await _suggest(client, ip="198.51.100.8")
    assert other.status_code == 200, other.text
    assert await fake_redis.get(f"ai:ip:198.51.100.8:{_today()}") == "1"


async def test_public_xff_port_stripped_same_counter(
    client, fake_redis, deepseek_key, monkeypatch
) -> None:
    _ok_handler(monkeypatch)
    for _ in range(3):
        resp = await _suggest(client, ip="198.51.100.5:8123")
        assert resp.status_code == 200, resp.text
    fourth = await _suggest(client, ip="198.51.100.5")
    assert fourth.status_code == 429, fourth.text
    assert await fake_redis.get(f"ai:ip:198.51.100.5:{_today()}") == "4"


async def test_room_free_429_on_fourth_call(
    client, fake_redis, db_session, deepseek_key, monkeypatch
) -> None:
    token = await _guest(client)
    room = await _make_room(client, token)
    _ok_handler(monkeypatch)
    for _ in range(3):
        resp = await _room_suggest(client, token, room["code"])
        assert resp.status_code == 200, resp.text
    fourth = await _room_suggest(client, token, room["code"])
    assert fourth.status_code == 429, fourth.text
    assert fourth.json()["limit"] == 3

    room_id = (
        await db_session.execute(select(Room.id).where(Room.code == room["code"]))
    ).scalar_one()
    key = f"ai:room:{room_id}:{_today()}"
    assert await fake_redis.get(key) == "4"
    assert await fake_redis.ttl(key) == ai_concierge.COUNTER_TTL_SECONDS


async def test_room_paid_429_on_31st_call(
    client, fake_redis, db_session, deepseek_key, monkeypatch
) -> None:
    token = await _guest(client)
    room = await _make_room(client, token)
    await db_session.execute(
        update(Room).where(Room.code == room["code"]).values(plan_code="cupid_plus")
    )
    await db_session.commit()
    _ok_handler(monkeypatch)
    for _ in range(30):
        resp = await _room_suggest(client, token, room["code"])
        assert resp.status_code == 200, resp.text
    thirty_first = await _room_suggest(client, token, room["code"])
    assert thirty_first.status_code == 429, thirty_first.text
    assert thirty_first.json()["limit"] == 30


async def test_room_non_participant_404(client, deepseek_key, monkeypatch) -> None:
    organizer = await _guest(client)
    room = await _make_room(client, organizer)
    outsider = await _guest(client)
    _ok_handler(monkeypatch)
    resp = await _room_suggest(client, outsider, room["code"])
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "not_a_participant"


async def test_redis_down_fail_open(client, deepseek_key, monkeypatch, _app) -> None:
    """Redis unavailable -> process the request (fail-open), no crash."""

    class _Down:
        async def incr(self, key: str):
            raise RuntimeError("redis down")

        async def expire(self, key: str, ttl: int):
            raise RuntimeError("redis down")

    from app.core.redis import get_redis

    _app.dependency_overrides[get_redis] = lambda: _Down()
    try:
        _ok_handler(monkeypatch)
        for _ in range(5):
            resp = await _suggest(client)
            assert resp.status_code == 200, resp.text
    finally:
        _app.dependency_overrides.pop(get_redis, None)


# --- 3. DeepSeek failure modes -------------------------------------------------


async def test_invalid_json_content_502(client, deepseek_key, monkeypatch) -> None:
    _ok_handler(monkeypatch, content="это не JSON")
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_bad_response"


async def test_wrong_ideas_count_502(client, deepseek_key, monkeypatch) -> None:
    _ok_handler(monkeypatch, ideas=_valid_ideas()[:3])
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_bad_response"


async def test_missing_key_502(client, deepseek_key, monkeypatch) -> None:
    broken = [
        {k: v for k, v in idea.items() if k != "why_fits"} for idea in _valid_ideas()
    ]
    _ok_handler(monkeypatch, ideas=broken)
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_bad_response"


async def test_code_fenced_json_ok(client, deepseek_key, monkeypatch) -> None:
    content = "```json\n" + json.dumps({"ideas": _valid_ideas()}, ensure_ascii=False) + "\n```"
    _ok_handler(monkeypatch, content=content)
    resp = await _suggest(client)
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["ideas"]) == 5


async def test_bad_price_type_502(client, deepseek_key, monkeypatch) -> None:
    ideas = _valid_ideas()
    ideas[2]["estimated_price_rub"] = "примерно тысяча"
    _ok_handler(monkeypatch, ideas=ideas)
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_bad_response"


async def test_deepseek_http_error_502_ai_unavailable(client, deepseek_key, monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"}, request=request)

    _install_transport(monkeypatch, handler)
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_unavailable"


async def test_deepseek_timeout_502_ai_unavailable(client, deepseek_key, monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    _install_transport(monkeypatch, handler)
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_unavailable"


async def test_deepseek_envelope_without_content_502(
    client, deepseek_key, monkeypatch
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []}, request=request)

    _install_transport(monkeypatch, handler)
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert resp.json()["detail"] == "ai_bad_response"


async def test_ai_failure_does_not_refund_counter(
    client, fake_redis, deepseek_key, monkeypatch
) -> None:
    _ok_handler(monkeypatch, content="not json")
    resp = await _suggest(client)
    assert resp.status_code == 502, resp.text
    assert await fake_redis.get(f"ai:ip:203.0.113.9:{_today()}") == "1"


# --- 4. ai_disabled (API key unset) -------------------------------------------


async def test_public_key_unset_503(client) -> None:
    resp = await _suggest(client)
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == "ai_disabled"


async def test_room_key_unset_503(client) -> None:
    token = await _guest(client)
    room = await _make_room(client, token)
    resp = await _room_suggest(client, token, room["code"])
    assert resp.status_code == 503, resp.text
    assert resp.json()["detail"] == "ai_disabled"


# --- 5. payload validation -----------------------------------------------------


async def test_budget_max_lt_min_422(client, deepseek_key) -> None:
    bad = {**BODY, "budget_max": 100, "budget_min": 500}
    resp = await _suggest(client, body=bad)
    assert resp.status_code == 422, resp.text


async def test_empty_recipient_profile_422(client, deepseek_key) -> None:
    resp = await _suggest(client, body={**BODY, "recipient_profile": "   "})
    assert resp.status_code == 422, resp.text


async def test_too_many_interests_422(client, deepseek_key) -> None:
    resp = await _suggest(
        client, body={**BODY, "interests": [f"i{i}" for i in range(11)]}
    )
    assert resp.status_code == 422, resp.text


# --- helpers -------------------------------------------------------------------


async def _guest(client) -> str:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/web-guest",
            json={"display_name": f"Guest {next(_seq):04d}"},
        )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def _make_room(client, organizer_token: str) -> dict:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/rooms",
            json={"title": f"AI room {next(_seq):04d}"},
            headers={"Authorization": f"Bearer {organizer_token}"},
        )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _room_suggest(client, token: str, code: str, body: dict | None = None):
    async with client() as ac:
        return await ac.post(
            f"/api/v1/rooms/{code}/ai-suggest",
            json=body or BODY,
            headers={"Authorization": f"Bearer {token}"},
        )
