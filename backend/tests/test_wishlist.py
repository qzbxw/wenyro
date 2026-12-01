"""Stage 06 tests: upload/WebP/local-fallback storage, SSRF-safe OG parser,
wishlist CRUD.

Network discipline: no test makes a real outbound HTTP request. The OG parser
transport is injected as httpx.MockTransport via the get_og_transport
dependency override; DNS is faked by monkeypatching socket.getaddrinfo; blocked
hosts are asserted both as literal-IP URLs and through the patched resolver.
"""

import io
import itertools
import json
import socket
import tempfile
import time
import uuid
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app.services import storage as storage_service

_seq = itertools.count()


@pytest.fixture(scope="module", autouse=True)
async def _wishlist_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    import app.models  # noqa: F401
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _guest(client, name: str | None = None) -> str:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/web-guest",
            json={"display_name": name or f"Guest {next(_seq):04d}"},
        )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def _make_room(client, organizer_token: str) -> str:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/rooms",
            json={"title": f"Room {next(_seq):04d}"},
            headers=_h(organizer_token),
        )
    assert resp.status_code == 201, resp.text
    return resp.json()["code"]


def _png_bytes(width: int = 1000, height: int = 600) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(180, 60, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _files(data: bytes, name: str = "photo.png", mime: str | None = None) -> dict:
    content = (name, data, mime) if mime else (name, data)
    return {"file": content}


async def _parse(client, token: str, url: str) -> httpx.Response:
    async with client() as ac:
        return await ac.post(
            "/api/v1/wishlist/parse-url", json={"url": url}, headers=_h(token)
        )


# ---------------------------------------------------------------------------
# MockTransport / fake DNS plumbing (zero real network)
# ---------------------------------------------------------------------------


@pytest.fixture
def og_transport_override(_app):
    """Injects a counting httpx.MockTransport into the parse-url endpoint.

    Usage: calls, cleanup = og_transport_override(handler) where handler is an
    async callable request -> httpx.Response.
    """

    def install(handler) -> tuple[list[httpx.Request], callable]:
        # Import inside the fixture: app.api.v1.* transitively builds the DB
        # engine at import time, which must happen after conftest sets
        # DATABASE_URL (same reason other modules import lazily).
        from app.api.v1 import wishlist as wishlist_api

        calls: list[httpx.Request] = []

        async def counting_handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            return await handler(request)

        _app.dependency_overrides[wishlist_api.get_og_transport] = (
            lambda: httpx.MockTransport(counting_handler)
        )
        return calls, cleanup

    def cleanup() -> None:
        from app.api.v1 import wishlist as wishlist_api

        _app.dependency_overrides.pop(wishlist_api.get_og_transport, None)

    return install


@pytest.fixture
def fake_dns(monkeypatch):
    """All hostnames resolve to the given IP — no real DNS in tests."""

    def install(ip: str = "93.184.216.34") -> None:
        records = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

        def fake_getaddrinfo(host, port, *args, **kwargs):
            return records

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    return install


# ---------------------------------------------------------------------------
# 1. Upload: validation, WebP conversion, resize, local fallback
# ---------------------------------------------------------------------------


async def test_upload_valid_png_converted_to_webp_local_fallback(client) -> None:
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            files=_files(_png_bytes(1000, 600)),
            headers=_h(token),
        )
    assert resp.status_code == 200, resp.text
    url = resp.json()["url"]
    assert url.startswith("/uploads/") and url.endswith(".webp")
    name = Path(url).name
    assert uuid.UUID(name[:32])  # deterministic <uuid4hex>.webp shape

    stored = Path(tempfile.gettempdir()) / "wenyro_uploads" / name
    assert stored.is_file()  # local fallback landed in {TEMP}/wenyro_uploads

    with Image.open(stored) as image:
        assert image.format == "WEBP"
        assert max(image.size) <= 800  # longest side downscaled, never upscaled

    # The conditional /uploads mount serves the stored file with a sniffed type.
    async with client() as ac:
        served = await ac.get(url)
    assert served.status_code == 200
    assert served.headers["content-type"] == "image/webp"


async def test_upload_small_image_not_upscaled(client) -> None:
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            files=_files(_png_bytes(120, 90)),
            headers=_h(token),
        )
    assert resp.status_code == 200
    name = Path(resp.json()["url"]).name
    with Image.open(Path(tempfile.gettempdir()) / "wenyro_uploads" / name) as image:
        assert image.size == (120, 90)


async def test_upload_oversized_bytes_413(client) -> None:
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            files=_files(b"x" * (storage_service.MAX_UPLOAD_BYTES + 1)),
            headers=_h(token),
        )
    assert resp.status_code == 413


async def test_upload_text_disguised_as_png_415(client) -> None:
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            files=_files(b"this is definitely not an image", name="fake.png"),
            headers=_h(token),
        )
    assert resp.status_code == 415


async def test_upload_gif_content_type_415(client) -> None:
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            files=_files(b"GIF89a whatever", name="anim.gif", mime="image/gif"),
            headers=_h(token),
        )
    assert resp.status_code == 415


async def test_upload_unauthenticated_401(client) -> None:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image", files=_files(_png_bytes(10, 10))
        )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# 2. SSRF defense for parse-url
# ---------------------------------------------------------------------------


async def test_parse_url_literal_loopback_ip_blocked(client, og_transport_override):
    token = await _guest(client)

    async def handler(request):  # pragma: no cover — must never run
        raise AssertionError("outbound request attempted to a blocked host")

    calls, cleanup = og_transport_override(handler)
    try:
        resp = await _parse(client, token, "http://127.0.0.1/x")
    finally:
        cleanup()
    assert resp.status_code == 200
    assert resp.json() == {"parsed": False, "reason": "blocked_host"}
    assert calls == []  # no outbound request was made


async def test_parse_url_patched_dns_private_ip_blocked(
    client, og_transport_override, fake_dns
):
    token = await _guest(client)

    async def handler(request):  # pragma: no cover — must never run
        raise AssertionError("outbound request attempted to a blocked host")

    calls, cleanup = og_transport_override(handler)
    fake_dns("192.168.1.10")
    try:
        resp = await _parse(client, token, "http://internal.shop.example/item")
    finally:
        cleanup()
    assert resp.status_code == 200
    assert resp.json() == {"parsed": False, "reason": "blocked_host"}
    assert calls == []


async def test_parse_url_metadata_ip_blocked(client, og_transport_override):
    token = await _guest(client)

    async def handler(request):  # pragma: no cover — must never run
        raise AssertionError("outbound request attempted to a blocked host")

    calls, cleanup = og_transport_override(handler)
    try:
        resp = await _parse(client, token, "http://169.254.169.254/latest/meta-data/")
    finally:
        cleanup()
    assert resp.json() == {"parsed": False, "reason": "blocked_host"}
    assert calls == []


async def test_parse_url_non_http_scheme_422(client):
    token = await _guest(client)
    resp = await _parse(client, token, "ftp://files.example/pub/x")
    assert resp.status_code == 422
    resp2 = await _parse(client, token, "javascript:alert(1)")
    assert resp2.status_code == 422


async def test_parse_url_success_with_mock_html(
    client, og_transport_override, fake_dns
):
    token = await _guest(client)
    html = (
        "<html><head>"
        '<meta property="og:title" content="Кофемашина DeLonghi">'
        '<meta property="og:image" content="https://cdn.shop.example/k.webp">'
        '<meta property="og:description" content="Отличная кофемашина">'
        '<meta property="og:price:amount" content="2999">'
        "</head><body></body></html>"
    )

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"].startswith("Mozilla/5.0")
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/p/coffee")
    finally:
        cleanup()
    assert resp.status_code == 200
    body = resp.json()
    assert body["parsed"] is True
    assert body["title"] == "Кофемашина DeLonghi"
    assert body["image_url"] == "https://cdn.shop.example/k.webp"
    assert body["price_rub"] == 2999
    assert len(calls) == 1


async def test_parse_url_price_from_json_ld(client, og_transport_override, fake_dns):
    token = await _guest(client)
    html = (
        "<html><head>"
        '<meta property="og:title" content="Чайник">'
        '<script type="application/ld+json">'
        + json.dumps(
            {"@type": "Product", "offers": {"@type": "Offer", "price": "1450.00"}}
        )
        + "</script></head></html>"
    )

    async def handler(request):
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    _calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/p/teapot")
    finally:
        cleanup()
    assert resp.json()["parsed"] is True
    assert resp.json()["price_rub"] == 1450


async def test_parse_url_timeout_is_soft_false(client, og_transport_override, fake_dns):
    token = await _guest(client)

    async def handler(request):
        raise httpx.ReadTimeout("upstream hang")

    _calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/slow")
    finally:
        cleanup()
    assert resp.status_code == 200  # never a 500
    assert resp.json()["parsed"] is False
    assert resp.json()["reason"] == "timeout"


async def test_parse_url_http_403_is_soft_false(client, og_transport_override, fake_dns):
    token = await _guest(client)

    async def handler(request):
        return httpx.Response(403, text="forbidden")

    _calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/private")
    finally:
        cleanup()
    assert resp.status_code == 200
    assert resp.json() == {"parsed": False, "reason": "http_403"}


async def test_parse_url_redirect_to_private_ip_blocked(
    client, og_transport_override, fake_dns
):
    token = await _guest(client)

    async def handler(request):
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/admin"})

    calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/open-redirect")
    finally:
        cleanup()
    assert resp.json() == {"parsed": False, "reason": "blocked_host"}
    assert len(calls) == 1  # only the first hop reached the transport


async def test_parse_url_unauthenticated_401(client):
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/parse-url", json={"url": "http://shop.example/x"}
        )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# 3. CRUD
# ---------------------------------------------------------------------------


async def test_create_personal_item_and_list(client):
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Книга «Таинственный сад»", "price_rub": 900},
            headers=_h(token),
        )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["room_id"] is None
    assert body["title"] == "Книга «Таинственный сад»"
    item_id = body["item_id"]

    async with client() as ac:
        listed = await ac.get("/api/v1/wishlist", headers=_h(token))
    assert listed.status_code == 200
    ids = [i["item_id"] for i in listed.json()["items"]]
    assert item_id in ids


async def test_create_with_url_only_no_title(client):
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist",
            json={"url": "https://shop.example/p/1", "price_rub": 100},
            headers=_h(token),
        )
    assert resp.status_code == 201, resp.text


async def test_create_without_title_and_url_422(client):
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist", json={"comment": "пусто"}, headers=_h(token)
        )
    assert resp.status_code == 422


async def test_create_room_bound_as_participant(client):
    token = await _guest(client)
    code = await _make_room(client, token)  # organizer auto-joins
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Носки", "room_code": code},
            headers=_h(token),
        )
    assert resp.status_code == 201, resp.text
    assert resp.json()["room_id"] is not None


async def test_create_room_bound_non_participant_404(client):
    organizer = await _guest(client)
    outsider = await _guest(client)
    code = await _make_room(client, organizer)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Чужое", "room_code": code},
            headers=_h(outsider),
        )
    assert resp.status_code == 404  # not 403: no participant enumeration


async def test_create_unknown_room_404(client):
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Что-то", "room_code": "ZZZZZZZZ"},
            headers=_h(token),
        )
    assert resp.status_code == 404


async def test_patch_by_owner_persists(client):
    token = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist", json={"title": "Старое"}, headers=_h(token)
            )
        ).json()
        resp = await ac.patch(
            f"/api/v1/wishlist/{created['item_id']}",
            json={"title": "Новое", "price_rub": 500, "sort_order": 7},
            headers=_h(token),
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["title"] == "Новое"
    assert resp.json()["price_rub"] == 500
    assert resp.json()["sort_order"] == 7
    async with client() as ac:
        listed = await ac.get("/api/v1/wishlist", headers=_h(token))
    stored = next(
        i for i in listed.json()["items"] if i["item_id"] == created["item_id"]
    )
    assert stored["title"] == "Новое"


async def test_patch_by_other_user_404(client):
    owner = await _guest(client)
    other = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist", json={"title": "Приват"}, headers=_h(owner)
            )
        ).json()
        resp = await ac.patch(
            f"/api/v1/wishlist/{created['item_id']}",
            json={"title": "Взлом"},
            headers=_h(other),
        )
    assert resp.status_code == 404


async def test_patch_missing_item_404(client):
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.patch(
            f"/api/v1/wishlist/{uuid.uuid4()}", json={"title": "x"}, headers=_h(token)
        )
    assert resp.status_code == 404


async def test_delete_owner_then_gone(client):
    token = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist", json={"title": "Одноразовое"}, headers=_h(token)
            )
        ).json()
        resp = await ac.delete(
            f"/api/v1/wishlist/{created['item_id']}", headers=_h(token)
        )
    assert resp.status_code == 200
    async with client() as ac:
        listed = await ac.get("/api/v1/wishlist", headers=_h(token))
    assert created["item_id"] not in [i["item_id"] for i in listed.json()["items"]]


async def test_delete_by_other_user_404(client):
    owner = await _guest(client)
    other = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist", json={"title": "Не трогать"}, headers=_h(owner)
            )
        ).json()
        resp = await ac.delete(
            f"/api/v1/wishlist/{created['item_id']}", headers=_h(other)
        )
    assert resp.status_code == 404


async def test_get_sorted_by_sort_order(client):
    token = await _guest(client)
    async with client() as ac:
        for order in (5, 1, 3):
            await ac.post(
                "/api/v1/wishlist",
                json={"title": f"Item {order}", "sort_order": order},
                headers=_h(token),
            )
        listed = await ac.get("/api/v1/wishlist", headers=_h(token))
    items = listed.json()["items"]
    mine = [i for i in items if i["title"].startswith("Item ") and i["sort_order"] in (1, 3, 5)]
    titles = [i["title"] for i in mine]
    assert titles == ["Item 1", "Item 3", "Item 5"]


async def test_personal_list_excludes_room_items(client):
    token = await _guest(client)
    code = await _make_room(client, token)
    async with client() as ac:
        await ac.post(
            "/api/v1/wishlist",
            json={"title": "Комнатная", "room_code": code},
            headers=_h(token),
        )
        await ac.post("/api/v1/wishlist", json={"title": "Личная"}, headers=_h(token))
        listed = await ac.get("/api/v1/wishlist", headers=_h(token))
    titles = [i["title"] for i in listed.json()["items"]]
    assert titles == ["Личная"]


# --- Stage 16A: room-scoped own-wishlist read (?room_code=) ------------------


async def test_room_list_own_items_only_and_ordered(client):
    token = await _guest(client)
    code_a = await _make_room(client, token)
    code_b = await _make_room(client, token)  # token is a participant of both
    async with client() as ac:
        await ac.post(
            "/api/v1/wishlist", json={"title": "Личная"}, headers=_h(token)
        )
        await ac.post(
            "/api/v1/wishlist",
            json={"title": "A1", "room_code": code_a, "sort_order": 5},
            headers=_h(token),
        )
        await ac.post(
            "/api/v1/wishlist",
            json={"title": "A2", "room_code": code_a, "sort_order": 1},
            headers=_h(token),
        )
        await ac.post(
            "/api/v1/wishlist",
            json={"title": "B1", "room_code": code_b},
            headers=_h(token),
        )
        listed_a = await ac.get(
            f"/api/v1/wishlist?room_code={code_a}", headers=_h(token)
        )
        listed_b = await ac.get(
            f"/api/v1/wishlist?room_code={code_b}", headers=_h(token)
        )
        personal = await ac.get("/api/v1/wishlist", headers=_h(token))
    assert listed_a.status_code == 200, listed_a.text
    items_a = listed_a.json()["items"]
    # Room-scoped read excludes personal items and the other room's items;
    # ordering matches the personal list (sort_order first).
    assert [i["title"] for i in items_a] == ["A2", "A1"]
    assert all(i["room_id"] is not None for i in items_a)
    assert [i["title"] for i in listed_b.json()["items"]] == ["B1"]
    assert [i["title"] for i in personal.json()["items"]] == ["Личная"]


async def test_room_list_empty_room_returns_empty_items(client):
    token = await _guest(client)
    code = await _make_room(client, token)
    async with client() as ac:
        resp = await ac.get(f"/api/v1/wishlist?room_code={code}", headers=_h(token))
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"items": []}


async def test_room_list_non_participant_unknown_and_anon_404_401(client):
    organizer = await _guest(client)
    outsider = await _guest(client)
    code = await _make_room(client, organizer)
    async with client() as ac:
        # Not 403: no participant enumeration (same pattern as create).
        assert (
            await ac.get(
                f"/api/v1/wishlist?room_code={code}", headers=_h(outsider)
            )
        ).status_code == 404
        assert (
            await ac.get("/api/v1/wishlist?room_code=ZZZZZZZZ", headers=_h(outsider))
        ).status_code == 404
        # Empty value is a lookup like any other -> 404, not the personal list.
        assert (
            await ac.get("/api/v1/wishlist?room_code=", headers=_h(outsider))
        ).status_code == 404
        assert (await ac.get(f"/api/v1/wishlist?room_code={code}")).status_code == 401


async def test_wishlist_crud_unauthenticated_401(client):
    async with client() as ac:
        assert (await ac.get("/api/v1/wishlist")).status_code == 401
        assert (
            await ac.post("/api/v1/wishlist", json={"title": "x"})
        ).status_code == 401
        assert (
            await ac.patch(f"/api/v1/wishlist/{uuid.uuid4()}", json={"title": "x"})
        ).status_code == 401
        assert (
            await ac.delete(f"/api/v1/wishlist/{uuid.uuid4()}")
        ).status_code == 401


# ---------------------------------------------------------------------------
# 4. Fix round 1 regressions
# ---------------------------------------------------------------------------


async def test_patch_explicit_null_not_null_fields_422(client):
    """Fix round 1 #1: {"title": null} / {"sort_order": null} -> 422, not 500."""
    token = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist", json={"title": "Есть"}, headers=_h(token)
            )
        ).json()
        resp_title = await ac.patch(
            f"/api/v1/wishlist/{created['item_id']}",
            json={"title": None},
            headers=_h(token),
        )
        resp_order = await ac.patch(
            f"/api/v1/wishlist/{created['item_id']}",
            json={"sort_order": None},
            headers=_h(token),
        )
    assert resp_title.status_code == 422
    assert resp_order.status_code == 422


async def test_patch_null_clears_nullable_fields(client):
    """Nullable columns accept null and clear; NOT NULL title survives."""
    token = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist",
                json={
                    "title": "Товар",
                    "url": "https://shop.example/p/9",
                    "price_rub": 2500,
                    "image_url": "/uploads/abc.webp",
                    "comment": "заметка",
                },
                headers=_h(token),
            )
        ).json()
        resp = await ac.patch(
            f"/api/v1/wishlist/{created['item_id']}",
            json={"url": None, "price_rub": None, "image_url": None, "comment": None},
            headers=_h(token),
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["url"] is None
    assert body["price_rub"] is None
    assert body["image_url"] is None
    assert body["comment"] is None
    assert body["title"] == "Товар"  # NOT NULL field untouched


async def test_parse_url_three_redirect_chain_ending_200_is_parsed(
    client, og_transport_override, fake_dns
):
    """Fix round 1 #2: exactly 3 redirects ending in 200 HTML must parse."""
    token = await _guest(client)
    html = '<html><head><meta property="og:title" content="Final"></head></html>'
    responses = iter(
        [
            httpx.Response(302, headers={"location": "http://shop.example/r2"}),
            httpx.Response(302, headers={"location": "http://shop.example/r3"}),
            httpx.Response(302, headers={"location": "http://shop.example/final"}),
            httpx.Response(200, text=html, headers={"content-type": "text/html"}),
        ]
    )

    async def handler(request):
        return next(responses)

    calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/start")
    finally:
        cleanup()
    body = resp.json()
    assert body["parsed"] is True, body
    assert body["title"] == "Final"
    assert len(calls) == 4  # start + 3 followed redirects


async def test_parse_url_fourth_redirect_refused(
    client, og_transport_override, fake_dns
):
    """A 4th redirect (would exceed MAX_REDIRECTS=3) is still refused."""
    token = await _guest(client)
    responses = iter(
        [
            httpx.Response(302, headers={"location": "http://shop.example/r2"}),
            httpx.Response(302, headers={"location": "http://shop.example/r3"}),
            httpx.Response(302, headers={"location": "http://shop.example/r4"}),
            httpx.Response(302, headers={"location": "http://shop.example/r5"}),
        ]
    )

    async def handler(request):
        return next(responses)

    calls, cleanup = og_transport_override(handler)
    fake_dns()
    try:
        resp = await _parse(client, token, "http://shop.example/start")
    finally:
        cleanup()
    assert resp.json() == {"parsed": False, "reason": "too_many_redirects"}
    assert len(calls) == 4


async def test_create_javascript_url_422(client):
    """Fix round 1 #3: arbitrary schemes must not be storable."""
    token = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist",
            json={"title": "XSS", "url": "javascript:alert(1)"},
            headers=_h(token),
        )
    assert resp.status_code == 422


async def test_create_image_url_uploads_path_ok_data_scheme_422(client):
    token = await _guest(client)
    async with client() as ac:
        ok = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Наше фото", "image_url": "/uploads/abc123.webp"},
            headers=_h(token),
        )
        bad = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Data URI", "image_url": "data:image/png;base64,AAAA"},
            headers=_h(token),
        )
        relative = await ac.post(
            "/api/v1/wishlist",
            json={"title": "Другой путь", "image_url": "/etc/passwd"},
            headers=_h(token),
        )
    assert ok.status_code == 201, ok.text
    assert ok.json()["image_url"] == "/uploads/abc123.webp"
    assert bad.status_code == 422
    assert relative.status_code == 422


async def test_patch_non_http_url_422(client):
    token = await _guest(client)
    async with client() as ac:
        created = (
            await ac.post(
                "/api/v1/wishlist", json={"title": "Товар"}, headers=_h(token)
            )
        ).json()
        resp = await ac.patch(
            f"/api/v1/wishlist/{created['item_id']}",
            json={"url": "ftp://files.example/pub/x"},
            headers=_h(token),
        )
    assert resp.status_code == 422


async def test_upload_oversized_content_length_413_early(client):
    """Fix round 1 #4: Content-Length over the limit -> 413 before the
    multipart parser runs (no file may be written)."""
    token = await _guest(client)
    uploads = Path(tempfile.gettempdir()) / "wenyro_uploads"
    before = set(uploads.iterdir()) if uploads.is_dir() else set()
    oversized = b"x" * (storage_service.MAX_UPLOAD_BYTES + 256 * 1024)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            files=_files(oversized),
            headers=_h(token),
        )
    assert resp.status_code == 413
    after = set(uploads.iterdir()) if uploads.is_dir() else set()
    assert after == before  # endpoint never ran


async def test_upload_chunked_oversized_413(client):
    """Chunked body (no Content-Length) is still aborted at the limit."""
    token = await _guest(client)
    oversized = storage_service.MAX_UPLOAD_BYTES + 256 * 1024
    boundary = "wenyrobounary7381"

    async def body_chunks():
        # First chunk: multipart part headers + some bytes; second chunk: the
        # rest — together far over the limit, sent without Content-Length.
        yield (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="big.png"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode() + b"x" * (64 * 1024)
        yield b"x" * (oversized - 64 * 1024) + f"\r\n--{boundary}--\r\n".encode()

    async with client() as ac:
        resp = await ac.post(
            "/api/v1/wishlist/upload-image",
            content=body_chunks(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
        )
    assert resp.status_code == 413


async def test_middleware_client_disconnect_does_not_spin():
    """Fix round 2 (N-1): client abort mid-chunked-upload must not spin.

    uvicorn 0.55 emits `http.disconnect` immediately and REPEATEDLY with no
    suspension point once the connection is lost. The old loop treated it as
    a buffered passthrough message and spun forever, freezing the event loop
    (reviewer live-proved: one aborted pre-auth upload -> +1.6 GB RSS and a
    dead server in ~1.5 s). Here a fake receive yields body chunks then the
    disconnect pattern; the middleware must return promptly, never call the
    app, and bound its receive calls.
    """
    from app.main import UploadSizeLimitMiddleware

    state = {"receives": 0, "app_calls": 0, "sends": 0}

    async def receive():
        state["receives"] += 1
        if state["receives"] <= 2:
            return {"type": "http.request", "body": b"x" * 1024, "more_body": True}
        # uvicorn's abort pattern: disconnect (repeatedly, ad infinitum).
        return {"type": "http.disconnect"}

    async def app(scope, receive, send):  # pragma: no cover — must never run
        state["app_calls"] += 1

    async def send(message):
        state["sends"] += 1

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/wishlist/upload-image",
        "headers": [],
    }
    middleware = UploadSizeLimitMiddleware(app)
    started = time.monotonic()
    await middleware(scope, receive, send)
    elapsed = time.monotonic() - started

    assert state["app_calls"] == 0  # aborted request never reaches the app
    assert state["sends"] == 0  # nothing is answered on a dead socket
    assert state["receives"] == 3  # bounded: broke on the FIRST disconnect
    assert elapsed < 1.0  # no spin


