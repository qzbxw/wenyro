#!/usr/bin/env python3
"""Visual gate — the 7 owner-mandated screenshots of the REAL built frontend.

Infrastructure (documented choice):
- Serves the production SvelteKit build with adapter-node itself
  (`node build/index.js`, PORT=<free port>) — the same artifact Caddy proxies
  to in production. If build/index.js is missing the script builds it first
  (`npm run build`), but the gate order runs the build before this script
  anyway.
- No backend runs. Every /api/** call is intercepted with Playwright
  `context.route` and answered with payloads in the EXACT api.ts shapes
  (Stage 12 types — nothing invented): RoomDetail, ChatThreadCard (masked
  santa object on the giftee side), ChatMessageView (sender "me" | masked |
  real card), MyAssignment, ValidateDrawResponse, ConstraintResponse,
  MarkReadResponse, AiSuggestResponse envelope. Any UNMOCKED /api path is
  logged loudly — that would indicate frontend/API drift.
- The chat WebSocket is mocked with `page.route_web_socket` (fix round 1,
  review minor 3): a pure-mock socket accepts the upgrade and delivers the
  backend's `{"type":"ready"}` subscription frame — exactly what chat.py
  sends right after accept — so shot 05 captures the drawer in its NORMAL
  connected state (enabled composer, no reconnect hint) instead of the
  silent-retry state a dead socket produces. The brief's "WS errors must
  silently retry and the drawer renders from REST" property is still the
  component's tested behavior (e2e covers the real wire); the deliverable
  screenshot shows the pristine product state.
- chromium comes from the playwright cache (~/.cache/ms-playwright,
  chromium-1193); set PLAYWRIGHT_BROWSERS_PATH if yours lives elsewhere.

Shot list (names fixed by the brief):
  01_home_dark_mobile.png          390x844  midnight_velvet
  02_home_light_mobile.png         390x844  frosted_porcelain
  03_home_dark_desktop.png         1280x800 midnight_velvet
  04_room_lobby_cupid_mobile.png   390x844  lobby + organizer panel +
                                      CupidMatrix with a live «Свести» pair
                                      and the «Можно жеребьёвать» badge
  05_room_revealed_chat_mobile.png 390x844  revealed giftee (GiftCard +
                                      status switcher) + open ChatDrawer
  06_upgrade_modal_mobile.png      390x844  UpgradeModal, BYN selected
  07_ai_gifts_mobile.png           390x844  /ai-gifts with idea cards

Capture policy: the viewport sizes above are mandated; shots whose content
spans more than one screen (01-04, 07 — the brief requires the footer,
participants, idea cards to be VISIBLE) are full-page captures at that
viewport width; shots defined by a fixed overlay state (05 drawer, 06 modal)
are exact viewport captures so overlays sit where they do on a real phone.
Every shot waits for networkidle + 800ms after the last interaction.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import urlencode, urlparse

REPO = Path(__file__).resolve().parent.parent
FRONTEND = REPO / "frontend"
SHOTS = REPO / "screenshots"

MOCK_CODE = "K7MNP2WX"
THREAD_SANTA = "11111111-1111-4111-8111-111111111111"
THREAD_GIFTEE = "22222222-2222-4222-8222-222222222222"
MASKED_SANTA = {
    "role": "santa",
    "label": "Твой Тайный Санта",
    "avatar": "/mascot/santa-mask.svg",
}
MIN_PNG_BYTES = 10 * 1024
SETTLE_MS = 800

PARTICIPANTS = [
    {"participant_id": "p-alina", "display_name": "Алина", "avatar_url": "",
     "wishlist_filled": True, "gift_status": "pending"},
    {"participant_id": "p-boris", "display_name": "Борис", "avatar_url": "",
     "wishlist_filled": True, "gift_status": "pending"},
    {"participant_id": "p-vera", "display_name": "Вера", "avatar_url": "",
     "wishlist_filled": False, "gift_status": "pending"},
    {"participant_id": "p-gleb", "display_name": "Глеб", "avatar_url": "",
     "wishlist_filled": True, "gift_status": "pending"},
    {"participant_id": "p-darya", "display_name": "Дарья", "avatar_url": "",
     "wishlist_filled": False, "gift_status": "pending"},
]

ROOM_BASE = {
    "code": MOCK_CODE,
    "title": "Тайный Санта отдела маркетинга",
    "description": "Жеребьёвка в четверг, бюджет до 2000 ₽",
    "status": "lobby",
    "plan_code": "cupid_plus",
    "budget_min": 500,
    "budget_max": 2000,
    "currency": "RUB",
    "theme_preset": "new_year",
    "participants_count": 5,
    "draw_mode": "cupid",
    "my_participant_id": "p-alina",
    "participants": PARTICIPANTS,
}

ROOM_DRAWN = {
    **ROOM_BASE,
    "status": "drawn",
    "my_assignment_hint": {"role": "santa"},
    "participants": [
        {**p, "gift_status": "bought" if p["participant_id"] == "p-alina" else "pending"}
        for p in PARTICIPANTS
    ],
}

MY_ASSIGNMENT = {
    "role": "santa",
    "receiver": {
        "participant_id": "p-boris",
        "display_name": "Борис",
        "avatar_url": "",
        "wishlist": [
            {
                "title": "Электрокофемолка",
                "url": "https://www.ozon.ru/context/detail/id/123456789/",
                "price_rub": 1890,
                "comment": "мечтает о свежем помоле",
            }
        ],
    },
}

BORIS_CARD = {
    "participant_id": "p-boris",
    "display_name": "Борис",
    "avatar_url": "",
}

THREADS = [
    {"thread_id": THREAD_SANTA, "room_code": MOCK_CODE, "role": "as_santa",
     "counterpart": BORIS_CARD, "unread_count": 1},
    {"thread_id": THREAD_GIFTEE, "room_code": MOCK_CODE, "role": "as_giftee",
     "counterpart": MASKED_SANTA, "unread_count": 0},
]

# GET /api/v1/wishlist?room_code=… (Stage 16A): the caller's (Алина's) own
# items in the mock room — the same `_item_card` serializer as the personal
# list, api.ts WishlistItem.
ROOM_WISHLIST = {
    "items": [
        {"item_id": "w-mock-0001", "room_id": "room-mock-0001",
         "title": "Тёплый плед", "url": None, "price_rub": 1200,
         "image_url": None, "comment": "бежевый, большой",
         "sort_order": 0, "created_at": "2026-12-01T10:00:00+00:00"},
        {"item_id": "w-mock-0002", "room_id": "room-mock-0001",
         "title": "Книга «Мастер и Маргарита»", "url": None, "price_rub": 700,
         "image_url": None, "comment": None,
         "sort_order": 1, "created_at": "2026-12-01T10:05:00+00:00"},
    ]
}

# The santa-side view of the as_santa thread (api.ts ChatMessageView):
# own messages are "me" (with read ticks in both states), Boris's messages
# carry his real card, one of them with a /uploads image.
CHAT_MESSAGES = [
    {"message_id": "m-01", "sender": BORIS_CARD, "body": "Привет! Жду жребий, очень интересно 🎁",
     "image_url": None, "read_at": "2026-12-01T16:02:00+00:00",
     "created_at": "2026-12-01T16:01:40+00:00"},
    {"message_id": "m-02", "sender": "me",
     "body": "Привет! Я ваш Тайный Санта — подскажите, что любите?",
     "image_url": None, "read_at": "2026-12-01T16:04:10+00:00",
     "created_at": "2026-12-01T16:03:05+00:00"},
    {"message_id": "m-03", "sender": "me", "body": "Кофе, книги или что-то для дома?",
     "image_url": None, "read_at": None, "created_at": "2026-12-01T16:03:30+00:00"},
    {"message_id": "m-04", "sender": BORIS_CARD,
     "body": "Обожаю кофе и настольные игры!",
     "image_url": "/uploads/chat-coffee.webp", "read_at": None,
     "created_at": "2026-12-01T16:05:12+00:00"},
]

def ozon_search(query: str) -> str:
    """The exact URL format the backend itself builds (ai_concierge)."""
    return "https://www.ozon.ru/search/?" + urlencode({"text": query})


def wb_search(query: str) -> str:
    return "https://www.wildberries.ru/catalog/0/search.aspx?" + urlencode({"search": query})


def idea(title: str, why: str, price: int, query: str) -> dict:
    """One AiIdea — all six keys, the exact api.ts shape."""
    return {
        "title": title,
        "why_fits": why,
        "estimated_price_rub": price,
        "search_query": query,
        "ozon_url": ozon_search(query),
        "wb_url": wb_search(query),
    }


AI_IDEAS = {
    "ideas": [
        idea(
            "Подписка на кофейный клуб",
            "Месяц свежеобжаренного зерна — подарок, который продолжается.",
            1500,
            "подписка на кофе",
        ),
        idea(
            "Настольная игра «Кодовые имена»",
            "Легкая командная игра для вечеров с друзьями — для любителя настолок.",
            1290,
            "кодовые имена настольная игра",
        ),
        idea(
            "Керамическая кружка ручной работы",
            "Утренний кофе в кружке от небольшого мастера — уютно и лично.",
            900,
            "керамическая кружка ручной работы",
        ),
    ]
}


def solid_png(rgb: tuple[int, int, int], width: int = 360, height: int = 240) -> bytes:
    """A small PNG for the mocked chat image (no external assets needed)."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    row = b"\x00" + bytes(rgb) * width
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(row * height))
        + chunk(b"IEND", b"")
    )


def fulfill_json(route, payload, status: int = 200) -> None:
    route.fulfill(
        status=status,
        content_type="application/json",
        body=json.dumps(payload, ensure_ascii=False),
    )


def make_api_handler(room: dict, *, chats: list | None = None,
                     messages: list | None = None,
                     assignment: dict | None = None):
    """Route handler answering the exact api.ts shapes for one scenario."""

    def handler(route) -> None:
        request = route.request
        path = urlparse(request.url).path
        if path == f"/api/v1/rooms/{MOCK_CODE}":
            return fulfill_json(route, room)
        if path == f"/api/v1/rooms/{MOCK_CODE}/validate-draw":
            return fulfill_json(route, {"valid": True})
        if path == f"/api/v1/rooms/{MOCK_CODE}/constraints":
            if request.method == "GET":
                # Stage 16A organizer-only read; the mock starts empty and
                # CupidMatrix mirrors further POST/DELETE locally.
                return fulfill_json(route, {"constraints": []})
            body = json.loads(request.post_data or "{}")
            return fulfill_json(
                route,
                {
                    "constraint_id": "c-mock-0001",
                    "constraint_type": body.get("constraint_type", "force"),
                    "giver_participant_id": body.get("giver_participant_id", ""),
                    "receiver_participant_id": body.get("receiver_participant_id", ""),
                },
                status=201,
            )
        if path == "/api/v1/wishlist":
            # Stage 16A room-scoped read (room_code is ignored — the mock
            # room has exactly one viewer, Алина).
            return fulfill_json(route, ROOM_WISHLIST)
        if path == f"/api/v1/rooms/{MOCK_CODE}/chats" and chats is not None:
            return fulfill_json(route, chats)
        if path == f"/api/v1/rooms/{MOCK_CODE}/my-assignment" and assignment is not None:
            return fulfill_json(route, assignment)
        if path == f"/api/v1/chats/{THREAD_SANTA}/messages" and messages is not None:
            return fulfill_json(route, messages)
        if path == f"/api/v1/chats/{THREAD_SANTA}/read":
            return fulfill_json(route, {"updated": 2})
        if path == "/api/v1/ai/suggest":
            return fulfill_json(route, AI_IDEAS)
        print(f"[mock] WARNING: unmocked API call {request.method} {path}")
        return fulfill_json(route, {"detail": "mock_missing"}, status=404)

    return handler


def wait_http_ok(url: str, deadline: float = 30.0) -> None:
    end = time.monotonic() + deadline
    last = "no answer"
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
                last = f"HTTP {response.status}"
        except Exception as err:  # noqa: BLE001 - retry loop
            last = repr(err)
        time.sleep(0.3)
    raise SystemExit(f"visual gate: frontend never came up at {url} ({last})")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def resolve_chromium(pw):
    """Launch the cached chromium. The host cache holds chromium-1193 while
    the pip playwright may expect another revision — fall back to the cached
    binary explicitly (brief: use the browsers in ~/.cache/ms-playwright,
    PLAYWRIGHT_BROWSERS_PATH respected by playwright automatically)."""
    try:
        return pw.chromium.launch()
    except Exception:
        cache = Path.home() / ".cache" / "ms-playwright"
        candidates = sorted(cache.glob("chromium-*/chrome-linux/chrome"), reverse=True)
        for candidate in candidates:
            if candidate.exists():
                print(f"[gate] default chromium missing — using cached {candidate}")
                return pw.chromium.launch(executable_path=str(candidate))
        raise


def run_shots(base_url: str) -> list[Path]:
    from playwright.sync_api import sync_playwright

    captured: list[Path] = []
    SHOTS.mkdir(exist_ok=True)

    def new_page(browser, width: int, height: int, theme: str | None = None):
        context = browser.new_context(
            viewport={"width": width, "height": height},
            device_scale_factor=2,
            locale="ru-RU",
            timezone_id="Europe/Moscow",
        )
        if theme is not None:
            context.add_init_script(
                f"try {{ localStorage.setItem('wenyro_theme', '{theme}'); }} catch (e) {{}}"
            )
        return context, context.new_page()

    def snap(page, name: str, full: bool) -> Path:
        path = SHOTS / name
        page.screenshot(path=str(path), full_page=full)
        captured.append(path)
        size = path.stat().st_size
        print(f"[shot] {name}: {size} bytes")
        return path

    def must(locator, label: str, timeout: float = 10.0) -> None:
        """Hard assert: the element is present and visible at capture time
        (the model running this gate cannot look at the PNGs, so the DOM
        state IS the visual evidence)."""
        locator.wait_for(state="visible", timeout=timeout * 1000)
        print(f"[verify] {label}")

    def must_viewport(page, locator, label: str) -> None:
        """Hard assert: the element's box is inside the viewport right now
        (for shots where an overlay defines the composition)."""
        locator.wait_for(state="visible", timeout=10_000)
        box = locator.bounding_box()
        height = page.viewport_size["height"]
        if box is None or box["y"] < -1 or box["y"] + box["height"] > height + 1:
            raise SystemExit(
                f"visual gate: {label} is NOT inside the viewport "
                f"(box={box}, viewport height={height})"
            )
        print(f"[verify] {label} (in viewport)")

    def must_home(page, label: str) -> None:
        must(page.get_by_role("heading", level=1), f"{label}: hero headline")
        must(page.locator("#room-title"), f"{label}: create-form title field")
        must(page.locator("#room-budget-min"), f"{label}: budget min field")
        must(page.locator("#room-budget-max"), f"{label}: budget max field")
        must(page.get_by_role("button", name="Купидон"), f"{label}: draw-mode selector")
        must(page.locator("footer"), f"{label}: footer visible")
        must(page.get_by_text("Поддержка: support@wenyro.com"), f"{label}: footer support line")
        # Stage 16B: the hero no longer carries its own red CTA — exactly one
        # «Создать комнату» button (the form submit) may exist.
        cta_count = page.get_by_role("button", name="Создать комнату").count()
        if cta_count != 1:
            raise SystemExit(f"visual gate: {label} expected 1 «Создать комнату» button, got {cta_count}")
        print(f"[verify] {label}: single create CTA")

    with sync_playwright() as pw:
        browser = resolve_chromium(pw)
        # 01 — home, dark mobile (default midnight_velvet).
        _, page = new_page(browser, 390, 844)
        page.goto(f"{base_url}/", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        must_home(page, "01")
        theme = page.evaluate("document.documentElement.dataset.theme")
        if theme != "midnight_velvet":
            raise SystemExit(f"visual gate: 01 expected midnight_velvet, got {theme!r}")
        print(f"[verify] 01: theme={theme}")
        snap(page, "01_home_dark_mobile.png", full=True)

        # 02 — home, light mobile (frosted_porcelain via saved theme).
        _, page = new_page(browser, 390, 844, theme="frosted_porcelain")
        page.goto(f"{base_url}/", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        must_home(page, "02")
        theme = page.evaluate("document.documentElement.dataset.theme")
        if theme != "frosted_porcelain":
            raise SystemExit(f"visual gate: 02 expected frosted_porcelain, got {theme!r}")
        print(f"[verify] 02: theme={theme}")
        snap(page, "02_home_light_mobile.png", full=True)

        # 03 — home, dark desktop.
        _, page = new_page(browser, 1280, 800)
        page.goto(f"{base_url}/", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        must_home(page, "03")
        snap(page, "03_home_dark_desktop.png", full=True)

        # 04 — cupid lobby: organizer panel + CupidMatrix with a live
        # «Свести» pair and the valid badge (real clicks through the
        # mocked constraints + validate-draw).
        context, page = new_page(browser, 390, 844)
        context.route("**/api/**", make_api_handler(ROOM_BASE))
        page.goto(f"{base_url}/r/{MOCK_CODE}", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        page.get_by_role("button", name="Алина → Борис").click()
        page.get_by_role("button", name="Свести").click()
        page.get_by_text("Можно жеребьёвать").first.wait_for(state="visible")
        page.wait_for_timeout(400)
        must(page.get_by_text("Панель организатора"), "04: organizer panel")
        cell_class = page.get_by_role("button", name="Алина → Борис").get_attribute("class") or ""
        if "border-gold" not in cell_class:
            raise SystemExit(f"visual gate: 04 the forced pair cell is not gold ({cell_class!r})")
        print("[verify] 04: CupidMatrix pair cell is the gold forced state")
        must(page.get_by_text("Можно жеребьёвать"), "04: valid-draw badge")
        must(page.get_by_role("heading", name="Участники"), "04: participants section")
        must(page.get_by_text("вишлист заполнен").first, "04: wishlist checkmarks")
        must(page.get_by_text("Тёплый плед"), "04: room wishlist items loaded (Stage 16A)")
        must(page.locator("footer"), "04: footer visible")
        snap(page, "04_room_lobby_cupid_mobile.png", full=True)
        context.close()

        # 05 — drawn room: reveal ceremony -> GiftCard -> open the
        # as_santa chat thread. The chat WS is a pure-mock socket that
        # delivers the backend's ready frame, so the drawer sits in its
        # NORMAL connected state (fix round 1: pristine deliverable shot,
        # no reconnect hint); the content itself comes from the REST mocks.
        context, page = new_page(browser, 390, 844)
        context.route("**/api/**", make_api_handler(
            ROOM_DRAWN, chats=THREADS, messages=CHAT_MESSAGES, assignment=MY_ASSIGNMENT))
        context.route(
            "**/uploads/chat-coffee.webp",
            lambda route: route.fulfill(
                status=200, content_type="image/png", body=solid_png((225, 29, 72))
            ),
        )

        def mock_chat_socket(ws):
            # chat.py sends {"type":"ready"} immediately after accept; the
            # pure-mock route reproduces exactly that contract.
            ws.send(json.dumps({"type": "ready"}))

        page.route_web_socket("**/ws/chat/**", mock_chat_socket)
        page.goto(f"{base_url}/r/{MOCK_CODE}", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        page.get_by_role(
            "button", name="Открыть коробку и узнать подопечного"
        ).click(force=True)  # the gift box floats infinitely — skip stability waits
        page.get_by_text("Ваш подопечный в этой комнате").wait_for(state="visible")
        page.get_by_role("button", name="Мой Подопечный").click()
        page.get_by_text("настольные игры").first.wait_for(state="visible")
        page.wait_for_timeout(SETTLE_MS)
        dialog = page.locator("div[role='dialog'][aria-label='Анонимный чат']")
        must(dialog, "05: ChatDrawer open")
        # Stage 16B: the mobile drawer is h-[82dvh], so the whole GiftCard
        # cannot sit above it any more — align the card's BOTTOM with the
        # drawer's top edge and let the status switcher live in the strip.
        dialog_box = dialog.bounding_box()
        if dialog_box is None:
            raise SystemExit("visual gate: 05 drawer has no bounding box")
        page.locator("article").evaluate(
            "el => window.scrollBy(0, el.getBoundingClientRect().bottom - "
            "document.querySelector(\"div[role='dialog'][aria-label='Анонимный чат']\").getBoundingClientRect().top)"
        )
        must(page.get_by_text("Ваш подопечный в этой комнате"), "05: GiftCard identity")
        must(page.get_by_text("Электрокофемолка"), "05: giftee wishlist item")
        must(page.get_by_role("button", name="Купил"), "05: status switcher")
        must_viewport(page, page.locator("#chat-draft"), "05: chat composer")
        must_viewport(
            page,
            page.get_by_text("настольные игры").first,
            "05: chat message with image",
        )
        must_viewport(
            page,
            page.get_by_role("button", name="Мой Санта", exact=True),
            "05: thread switcher",
        )
        # Pristine connected state (review minor 3): the mocked WS answered
        # ready, so no reconnect/terminal hint may be anywhere in the DOM.
        for hint in ("Чат переподключается", "Сессия чата закрыта"):
            if page.get_by_text(hint).count() > 0:
                raise SystemExit(f"visual gate: 05 reconnect hint visible ({hint})")
        print("[verify] 05: no WS reconnect hint — pristine connected chat")
        # Geometry (h-[82dvh] drawer): the GiftCard must START above the
        # drawer panel, with its status switcher inside the visible strip.
        article_box = page.locator("article").bounding_box()
        bought = page.get_by_role("button", name="Купил").bounding_box()
        if (
            article_box is None
            or bought is None
            or article_box["y"] >= dialog_box["y"] + 1
            or bought["y"] < 0
            or bought["y"] + bought["height"] > dialog_box["y"] + 1
        ):
            raise SystemExit(
                f"visual gate: 05 GiftCard/status switcher not framed above the "
                f"drawer (article={article_box}, bought={bought}, dialog={dialog_box})"
            )
        print("[verify] 05: GiftCard starts above the drawer, status switcher in the strip")
        snap(page, "05_room_revealed_chat_mobile.png", full=False)
        context.close()

        # 06 — UpgradeModal from the same lobby: BYN selected, recalculated
        # prices, promo field and the payment-methods line in view.
        context, page = new_page(browser, 390, 844)
        context.route("**/api/**", make_api_handler(ROOM_BASE))
        page.goto(f"{base_url}/r/{MOCK_CODE}", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        page.get_by_role("button", name="Улучшить тариф").click()
        page.get_by_role("dialog", name="Тарифы комнаты").wait_for(state="visible")
        page.get_by_role("button", name="Br BYN").click()
        page.get_by_text("Ориентировочный пересчёт. Списание в ₽.").wait_for(state="visible")
        dialog = page.locator("div[role='dialog'][aria-label='Тарифы комнаты']")
        # The tariff list scrolls UNDER the sticky header now.
        dialog.locator("div.overflow-y-auto").evaluate("el => el.scrollTop = el.scrollHeight")
        page.wait_for_timeout(400)
        pressed = page.get_by_role("button", name="Br BYN").get_attribute("aria-pressed")
        if pressed != "true":
            raise SystemExit(f"visual gate: 06 BYN toggle not selected (aria-pressed={pressed!r})")
        print("[verify] 06: BYN currency selected")
        must(page.get_by_text("Ориентировочный пересчёт. Списание в ₽."), "06: recalc note")
        must(page.get_by_text("≈ 23 Br").first, "06: recalculated BYN price (integer ≈)")
        must_viewport(
            page,
            page.get_by_text("Способы оплаты: СБП / Мир / Белкарт-Мир / Крипта"),
            "06: payment methods line",
        )
        must_viewport(page, page.locator("#upgrade-promo"), "06: promo field")
        # Sticky header (Stage 16B): title + currency toggle + close button
        # must be visible — inside the viewport — even with the list fully
        # scrolled to the bottom (по образцу shot 05's hint assert).
        must_viewport(page, page.get_by_text("Тариф комнаты").first, "06: sticky header title")
        must_viewport(page, page.get_by_role("button", name="Br BYN"), "06: sticky currency toggle")
        must_viewport(page, page.get_by_role("button", name="Закрыть", exact=True), "06: sticky close button")
        snap(page, "06_upgrade_modal_mobile.png", full=False)
        context.close()

        # 07 — /ai-gifts: real form submit against the mocked envelope,
        # idea cards with mono ₽ prices and Ozon/WB buttons.
        context, page = new_page(browser, 390, 844)
        context.route("**/api/**", make_api_handler(ROOM_BASE))
        page.goto(f"{base_url}/ai-gifts", wait_until="networkidle")
        page.wait_for_timeout(SETTLE_MS)
        page.fill("#ai-profile", "Сестра 27 лет, любит кофе, йогу и уютные свитеры")
        page.fill("#ai-interests", "кофе, йога, настольные игры")
        page.fill("#ai-budget-min", "500")
        page.fill("#ai-budget-max", "3000")
        page.get_by_role("button", name="Подобрать подарки").click()
        page.get_by_text("Кодовые имена").first.wait_for(state="visible")
        page.wait_for_timeout(400)
        cards = page.locator("article")
        if cards.count() != 3:
            raise SystemExit(f"visual gate: 07 expected 3 idea cards, got {cards.count()}")
        print("[verify] 07: three AI idea cards rendered")
        must(page.get_by_text("Подписка на кофейный клуб"), "07: idea title")
        must(page.get_by_text("Кодовые имена").first, "07: idea title 2")
        must(page.get_by_text("≈ 1 290 ₽"), "07: mono ₽ price")
        must(page.get_by_role("link", name="Ozon").first, "07: Ozon button")
        must(page.get_by_role("link", name="WB").first, "07: WB button")
        snap(page, "07_ai_gifts_mobile.png", full=True)
        context.close()

        browser.close()

    return captured


def main() -> int:
    build_entry = FRONTEND / "build" / "index.js"
    if not build_entry.exists():
        print("[gate] build/index.js missing — running npm run build first")
        subprocess.run(["npm", "run", "build"], cwd=FRONTEND, check=True)

    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        ["node", "build/index.js"],
        cwd=FRONTEND,
        env={
            # Inherit PATH (node may live in nvm) — only server binding vars
            # are overridden; NODE_ENV matters for adapter-node.
            **os.environ,
            "NODE_ENV": "production",
            "PORT": str(port),
            "HOST": "127.0.0.1",
            "ORIGIN": base_url,
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_http_ok(f"{base_url}/")
        run_shots(base_url)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    expected = [
        "01_home_dark_mobile.png",
        "02_home_light_mobile.png",
        "03_home_dark_desktop.png",
        "04_room_lobby_cupid_mobile.png",
        "05_room_revealed_chat_mobile.png",
        "06_upgrade_modal_mobile.png",
        "07_ai_gifts_mobile.png",
    ]
    failures: list[str] = []
    for name in expected:
        path = SHOTS / name
        if not path.exists():
            failures.append(f"{name}: missing")
            continue
        size = path.stat().st_size
        data = path.read_bytes()
        width, height = struct.unpack(">II", data[16:24])
        print(f"[gate] {name}: {width}x{height}, {size} bytes")
        if size < MIN_PNG_BYTES:
            failures.append(f"{name}: only {size} bytes (< {MIN_PNG_BYTES})")
        # Viewport-mandated sizes (device_scale_factor=2 doubles pixels).
        expect_exact = {
            "01_home_dark_mobile.png": (780, None),
            "02_home_light_mobile.png": (780, None),
            "03_home_dark_desktop.png": (2560, None),
            "04_room_lobby_cupid_mobile.png": (780, None),
            "05_room_revealed_chat_mobile.png": (780, 1688),
            "06_upgrade_modal_mobile.png": (780, 1688),
            "07_ai_gifts_mobile.png": (780, None),
        }
        want_width, want_height = expect_exact[name]
        if width != want_width:
            failures.append(f"{name}: width {width} != {want_width}")
        if want_height is not None and height != want_height:
            failures.append(f"{name}: height {height} != {want_height}")
        if want_height is None and height < 1600:
            failures.append(f"{name}: full-page height {height} looks too short")
    if failures:
        print("\nVISUAL GATE: FAIL")
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1
    print(f"\nVISUAL GATE: PASS — {len(expected)} screenshots in {SHOTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
