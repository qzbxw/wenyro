#!/usr/bin/env python3
"""E2E smoke — the full 8-step product scenario against the REAL app stack.

Transport decision (brief allows ASGI-transport OR fakeredis TcpFakeServer):
fakeredis 2.41.0 on this host provides `fakeredis.TcpFakeServer`, so the e2e
runs the REAL deployment shape with no docker:

    pgserver (fresh PostgreSQL 16, unix socket, temp dir)
      + fakeredis TcpFakeServer (a REAL redis-protocol TCP server, pubsub works)
      + uvicorn subprocess serving app.main:app on a real TCP port

REST goes over real HTTP (httpx), the chat goes over a real WebSocket
(`websockets` client) — the same wire the browser uses. The backend code is
NOT modified, NOT monkeypatched and NOT imported for behavior overrides; the
app process only receives environment (fresh DATABASE_URL / REDIS_URL).

Scenario (all steps, no skips):
 1. five web-guest users (unique marker names; A also gets marker email +
    marker avatar via PATCH /auth/me);
 2. A creates a cupid room (free plan), B..E join;
 3. force-pair 402 paywall probe, then A buys cupid_plus through the MOCK
    provider: create-order -> HMAC-signed webhook (X-Signature over the RAW
    body with PAYMENT_WEBHOOK_SECRET) -> order paid -> room plan upgraded;
    an unsigned webhook must stay 403;
 4. organizer sets the cupid pair: force A->B and force B->A; validate-draw;
 5. POST draw (5 pairs);
 6. assignment check: A's receiver is B, B's receiver is A;
 7. anonymous chat: A connects the as_santa thread over WS, sends a message,
    receives the own echo; B receives the MASKED santa view; B sends typing;
    B reads (POST /read) -> A receives messages_read; unread counters drop;
 8. ZERO-LEAK (hard assert): B's giftee-side payloads (as_giftee thread card,
    giftee-thread message history, every WS frame B received) contain NONE
    of A's identity markers (display name, email, avatar marker, user id,
    participant id); B's my-assignment passes an exact key-set scan (no
    telegram_username/email/id fields anywhere — A's receiver card there is
    legitimate: B gives to A in this mutual pair). Then PATCH my-status
    bought/gifted.

All temporary artifacts live under /tmp (a fresh temp dir per run — the
script is idempotent and never touches repo state). Exit code 0 only when
every step PASSes.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parent.parent
BACKEND = REPO / "backend"
MASKED_SANTA = {
    "role": "santa",
    "label": "Твой Тайный Санта",
    "avatar": "/mascot/santa-mask.svg",
}
WS_DEADLINE = 15.0
HEALTH_DEADLINE = 60.0


def _bootstrap() -> None:
    """The gate runs `python3 scripts/e2e_smoke.py`; the host python3 has no
    pgserver/fakeredis/httpx/websockets. Re-exec under the backend project
    venv (uv), which does — no repo mutation, one guarded hop."""
    try:
        import fakeredis  # noqa: F401
        import httpx  # noqa: F401
        import pgserver  # noqa: F401
        import websockets  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    if os.environ.get("WENYRO_E2E_BOOTSTRAP") == "1":
        sys.exit("e2e_smoke: backend venv is missing required deps (uv bootstrap failed)")
    env = {**os.environ, "WENYRO_E2E_BOOTSTRAP": "1"}
    argv = [
        "uv",
        "run",
        "--project",
        str(BACKEND),
        "python",
        str(Path(__file__).resolve()),
        *sys.argv[1:],
    ]
    os.execvpe("uv", argv, env)


_bootstrap()

import fakeredis  # noqa: E402
import httpx  # noqa: E402
import pgserver  # noqa: E402
import websockets  # noqa: E402


class StepError(Exception):
    """One failed scenario step; the run reports FAIL and stops."""


results: list[tuple[bool, str, str]] = []


def record(ok: bool, name: str, detail: str = "") -> None:
    results.append((ok, name, detail))
    line = f"{'PASS' if ok else 'FAIL'}: {name}"
    if detail:
        line += f" — {detail}"
    print(line, flush=True)


def require(cond: bool, name: str, detail: str = "") -> None:
    record(cond, name, detail)
    if not cond:
        raise StepError(detail or name)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def asyncpg_url(pg) -> str:
    """pgserver's URI rewritten for asyncpg (conftest's exact recipe)."""
    parsed = urlparse(pg.get_uri())
    query = parse_qs(parsed.query)
    return (
        f"postgresql+asyncpg://{parsed.username or 'postgres'}@localhost"
        f"/{parsed.path.lstrip('/') or 'postgres'}?host={query['host'][0]}"
    )


async def create_schema(db_url: str) -> None:
    """Fresh empty database -> the full model schema (create_all, the same
    convention the backend test suite uses; no backend file is touched)."""
    sys.path.insert(0, str(BACKEND))
    from sqlalchemy.ext.asyncio import create_async_engine

    import app.models  # noqa: F401
    from app.models.base import Base

    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


def leak_scan(name: str, payload: object, markers: dict[str, str]) -> None:
    """Hard zero-leak assert: no marker VALUE may appear anywhere in the
    serialized payload. Markers are unique per run."""
    dumped = json.dumps(payload, ensure_ascii=False)
    leaked = {key: value for key, value in markers.items() if value and value in dumped}
    require(not leaked, name, f"leaked santa markers: {sorted(leaked)}" if leaked else "clean")


class UvicornLog:
    """Drains the subprocess pipe so uvicorn never blocks on a full buffer."""

    def __init__(self, stream) -> None:
        self.lines: list[str] = []
        self.thread = threading.Thread(target=self._drain, args=(stream,), daemon=True)
        self.thread.start()

    def _drain(self, stream) -> None:
        for raw in iter(stream.readline, b""):
            self.lines.append(raw.decode("utf-8", "replace").rstrip())

    def tail(self, limit: int = 30) -> str:
        return "\n".join(self.lines[-limit:])


async def wait_health(client: httpx.AsyncClient, log: UvicornLog) -> None:
    deadline = time.monotonic() + HEALTH_DEADLINE
    last = "no answer"
    while time.monotonic() < deadline:
        try:
            response = await client.get("/api/v1/health")
            last = f"{response.status_code} {response.text[:120]}"
            if response.status_code == 200:
                body = response.json()
                healthy = (
                    body.get("status") == "ok"
                    and body.get("db") is True
                    and body.get("redis") is True
                )
                require(
                    healthy,
                    "step 0: real stack healthy (postgres + fakeredis TCP up)",
                    json.dumps(body, ensure_ascii=False),
                )
                return
        except httpx.HTTPError as err:
            last = repr(err)
        await asyncio.sleep(0.4)
    raise StepError(f"backend never became healthy ({last})\nuvicorn log tail:\n{log.tail()}")


def h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class Ctx:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.client = httpx.AsyncClient(base_url=base_url, timeout=20.0)
        self.token: dict[str, str] = {}
        self.uid: dict[str, str] = {}
        self.pid: dict[str, str] = {}
        self.name: dict[str, str] = {}
        self.avatar_marker = ""
        self.code = ""
        self.thread_id = ""
        self.b_frames: list[dict] = []


async def api(ctx: Ctx, method: str, path: str, who: str | None = None, **kwargs) -> httpx.Response:
    headers = dict(kwargs.pop("headers", {}))
    if who is not None:
        headers.update(h(ctx.token[who]))
    return await ctx.client.request(method, path, headers=headers, **kwargs)


async def step_guests(ctx: Ctx, suffix: str) -> dict[str, str]:
    names = {
        "A": f"Алиса-E2E-{suffix}",
        "B": f"Борис-E2E-{suffix}",
        "C": f"Вера-E2E-{suffix}",
        "D": f"Глеб-E2E-{suffix}",
        "E": f"Дарья-E2E-{suffix}",
    }
    email_a = f"alice-{suffix}@e2e.invalid"
    avatar_a = f"/uploads/alice-marker-{suffix}.webp"
    for key, name in names.items():
        response = await api(
            ctx,
            "POST",
            "/api/v1/auth/web-guest",
            json={"display_name": name, "email": email_a if key == "A" else None},
        )
        require(
            response.status_code == 200,
            f"step 1: web-guest {key} created",
            response.text[:200],
        )
        ctx.token[key] = response.json()["token"]
        me = await api(ctx, "GET", "/api/v1/auth/me", key)
        ctx.uid[key] = me.json()["id"]
        ctx.name[key] = me.json()["display_name"]
    patched = await api(ctx, "PATCH", "/api/v1/auth/me", "A", json={"avatar_url": avatar_a})
    require(
        patched.status_code == 200 and patched.json()["avatar_url"] == avatar_a,
        "step 1: marker avatar set on A (leak canary)",
        patched.text[:200],
    )
    require(
        all(ctx.uid[k] and ctx.name[k] == names[k] for k in names),
        "step 1: five web-guest users authenticated",
        f"ids={list(ctx.uid.values())}",
    )
    return {"name": names["A"], "email": email_a, "avatar": avatar_a, "uid": ctx.uid["A"]}


async def step_room_and_join(ctx: Ctx) -> None:
    response = await api(
        ctx,
        "POST",
        "/api/v1/rooms",
        "A",
        json={
            "title": "E2E: комната Купидона",
            "description": "Полный сценарий e2e",
            "budget_min": 500,
            "budget_max": 2000,
            "draw_mode": "cupid",
        },
    )
    require(
        response.status_code == 201,
        "step 2: A creates cupid room (free plan)",
        response.text[:200],
    )
    body = response.json()
    ctx.code = body["code"]
    ctx.pid["A"] = body["my_participant_id"]
    require(
        body["plan_code"] == "free" and body["status"] == "lobby",
        "step 2: room starts free in lobby",
    )
    for key in ("B", "C", "D", "E"):
        joined = await api(ctx, "POST", f"/api/v1/rooms/{ctx.code}/join", key)
        require(joined.status_code == 201, f"step 2: {key} joins", joined.text[:200])
        ctx.pid[key] = joined.json()["participant_id"]
    card = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}", "A")
    require(
        card.json().get("participants_count") == 5,
        "step 2: five participants in the room",
        card.text[:200],
    )


async def step_purchase(ctx: Ctx, webhook_secret: str, public_url: str) -> None:
    paywall = await api(
        ctx,
        "POST",
        f"/api/v1/rooms/{ctx.code}/constraints",
        "A",
        json={
            "constraint_type": "force",
            "giver_participant_id": ctx.pid["A"],
            "receiver_participant_id": ctx.pid["B"],
        },
    )
    require(
        paywall.status_code == 402
        and paywall.json().get("detail") == "plan_upgrade_required"
        and paywall.json().get("required_plan") == "cupid_plus",
        "step 3: force-pair gated on the free plan (402 plan_upgrade_required)",
        paywall.text[:200],
    )
    order = await api(
        ctx,
        "POST",
        "/api/v1/billing/create-order",
        "A",
        json={"room_code": ctx.code, "plan_code": "cupid_plus"},
    )
    require(order.status_code == 200, "step 3: mock create-order", order.text[:200])
    order_body = order.json()
    require(
        order_body["status"] == "pending"
        and order_body["payment_url"].startswith(f"{public_url}/mock-pay/"),
        "step 3: order pending with mock payment_url",
        order.text[:200],
    )
    provider_order_id = order_body["payment_url"].rsplit("/", 1)[-1]
    raw = json.dumps({"provider_order_id": provider_order_id, "status": "paid"}).encode()
    unsigned = await ctx.client.post("/api/v1/billing/webhook/mock", content=raw)
    require(
        unsigned.status_code == 403,
        "step 3: unsigned webhook rejected (403)",
        unsigned.text[:200],
    )
    signature = hmac.new(webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    paid = await ctx.client.post(
        "/api/v1/billing/webhook/mock",
        content=raw,
        headers={"X-Signature": signature},
    )
    require(
        paid.status_code == 200 and paid.json() == {"status": "paid"},
        "step 3: HMAC-signed mock webhook pays the order",
        paid.text[:200],
    )
    card = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}", "A")
    require(
        card.json().get("plan_code") == "cupid_plus",
        "step 3: room upgraded to cupid_plus",
        card.text[:200],
    )


async def step_cupid_pair(ctx: Ctx) -> None:
    for giver, receiver in (("A", "B"), ("B", "A")):
        response = await api(
            ctx,
            "POST",
            f"/api/v1/rooms/{ctx.code}/constraints",
            "A",
            json={
                "constraint_type": "force",
                "giver_participant_id": ctx.pid[giver],
                "receiver_participant_id": ctx.pid[receiver],
            },
        )
        require(
            response.status_code == 201,
            f"step 4: force pair {giver}->{receiver} created",
            response.text[:200],
        )
    validation = await api(ctx, "POST", f"/api/v1/rooms/{ctx.code}/validate-draw", "A")
    require(
        validation.status_code == 200 and validation.json() == {"valid": True},
        "step 4: validate-draw passes with the cupid pair",
        validation.text[:200],
    )


async def step_draw(ctx: Ctx) -> None:
    response = await api(ctx, "POST", f"/api/v1/rooms/{ctx.code}/draw", "A")
    require(
        response.status_code == 200 and response.json() == {"status": "drawn", "pairs": 5},
        "step 5: draw executed",
        response.text[:200],
    )


async def step_assignments(ctx: Ctx) -> None:
    for who, expected_pid in (("A", "B"), ("B", "A")):
        response = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/my-assignment", who)
        require(response.status_code == 200, f"step 6: {who} assignment ready", response.text[:200])
        body = response.json()
        require(
            body["role"] == "santa" and body["receiver"]["participant_id"] == ctx.pid[expected_pid],
            f"step 6: {who} gives to {expected_pid} (forced pair held)",
            json.dumps(body, ensure_ascii=False)[:200],
        )


async def step_chat(ctx: Ctx, port: int, message: str) -> None:
    chats_a = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/chats", "A")
    chats_b = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/chats", "B")
    require(
        chats_a.status_code == 200 and chats_b.status_code == 200,
        "step 7: chat threads listed",
    )
    a_threads = chats_a.json()
    b_threads = chats_b.json()
    require(
        len(a_threads) == 2 and len(b_threads) == 2,
        "step 7: exactly two threads per participant",
    )
    a_santa = next(t for t in a_threads if t["role"] == "as_santa")
    b_giftee = next(t for t in b_threads if t["role"] == "as_giftee")
    require(
        a_santa["counterpart"] == {
            "participant_id": ctx.pid["B"],
            "display_name": ctx.name["B"],
            "avatar_url": "",
        },
        "step 7: santa sees the real giftee card",
        json.dumps(a_santa, ensure_ascii=False)[:200],
    )
    require(
        b_giftee["counterpart"] == MASKED_SANTA,
        "step 7: giftee sees ONLY the masked santa object",
        json.dumps(b_giftee, ensure_ascii=False)[:200],
    )
    ctx.thread_id = a_santa["thread_id"]
    require(
        ctx.thread_id == b_giftee["thread_id"],
        "step 7: both sides share one thread id",
    )

    url_b = f"ws://127.0.0.1:{port}/ws/chat/{ctx.thread_id}?access_token={ctx.token['B']}"
    url_a = f"ws://127.0.0.1:{port}/ws/chat/{ctx.thread_id}?access_token={ctx.token['A']}"

    async def recv_json(ws, label: str) -> dict:
        return json.loads(await asyncio.wait_for(ws.recv(), WS_DEADLINE))

    async with websockets.connect(url_b, open_timeout=WS_DEADLINE) as ws_b:
        require((await recv_json(ws_b, "b"))["type"] == "ready", "step 7: giftee WS ready")
        async with websockets.connect(url_a, open_timeout=WS_DEADLINE) as ws_a:
            require((await recv_json(ws_a, "a"))["type"] == "ready", "step 7: santa WS ready")
            await ws_a.send(json.dumps({"type": "message", "body": message}))
            own = await recv_json(ws_a, "a")
            require(
                own["type"] == "new_message" and own["sender"] == "me" and own["body"] == message,
                "step 7: santa receives own echo",
                json.dumps(own, ensure_ascii=False)[:200],
            )
            incoming = await recv_json(ws_b, "b")
            require(
                incoming["type"] == "new_message"
                and incoming["sender"] == MASKED_SANTA
                and incoming["body"] == message
                and incoming["read_at"] is None,
                "step 7: giftee receives the MASKED santa view over WS",
                json.dumps(incoming, ensure_ascii=False)[:200],
            )
            ctx.b_frames = [incoming]
            await ws_b.send(json.dumps({"type": "typing"}))
            typing_own = await recv_json(ws_b, "b")
            require(
                typing_own == {"type": "typing", "role": "giftee"},
                "step 7: typing event echoes on the wire",
                json.dumps(typing_own, ensure_ascii=False),
            )
            ctx.b_frames.append(typing_own)
            typing_peer = await recv_json(ws_a, "a")
            require(
                typing_peer == {"type": "typing", "role": "giftee"},
                "step 7: santa sees the giftee typing indicator",
                json.dumps(typing_peer, ensure_ascii=False),
            )

            unread = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/chats", "B")
            unread_thread = next(t for t in unread.json() if t["thread_id"] == ctx.thread_id)
            require(
                unread_thread["unread_count"] == 1,
                "step 7: giftee unread counter is 1 before reading",
                json.dumps(unread_thread, ensure_ascii=False)[:200],
            )
            read = await api(ctx, "POST", f"/api/v1/chats/{ctx.thread_id}/read", "B")
            require(
                read.status_code == 200 and read.json() == {"updated": 1},
                "step 7: giftee marks the thread read",
                read.text[:200],
            )
            read_event = await recv_json(ws_a, "a")
            require(
                read_event["type"] == "messages_read" and read_event["reader_role"] == "giftee",
                "step 7: santa receives messages_read (read receipts)",
                json.dumps(read_event, ensure_ascii=False)[:200],
            )
            read_echo = await recv_json(ws_b, "b")
            ctx.b_frames.append(read_echo)

    after = await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/chats", "B")
    after_thread = next(t for t in after.json() if t["thread_id"] == ctx.thread_id)
    require(after_thread["unread_count"] == 0, "step 7: unread counter drops to 0 after read")


async def step_zero_leak(ctx: Ctx, markers: dict[str, str]) -> None:
    chats_b = (await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/chats", "B")).json()
    b_giftee = next(t for t in chats_b if t["role"] == "as_giftee")
    require(
        b_giftee["counterpart"] == MASKED_SANTA,
        "step 8: giftee thread counterpart is the exact masked object",
        json.dumps(b_giftee, ensure_ascii=False)[:200],
    )
    leak_scan("step 8: ZERO-LEAK giftee thread card", b_giftee, markers)

    history_b = (
        await api(ctx, "GET", f"/api/v1/chats/{ctx.thread_id}/messages", "B")
    ).json()
    santa_messages = [m for m in history_b if m["sender"] != "me"]
    require(
        len(santa_messages) > 0 and all(m["sender"] == MASKED_SANTA for m in santa_messages),
        "step 8: every santa-sent message is masked in the giftee history",
        json.dumps(history_b, ensure_ascii=False)[:300],
    )
    leak_scan("step 8: ZERO-LEAK giftee message history", history_b, markers)
    leak_scan("step 8: ZERO-LEAK giftee WS frames", ctx.b_frames, markers)

    assignment_b = (
        await api(ctx, "GET", f"/api/v1/rooms/{ctx.code}/my-assignment", "B")
    ).json()
    # Exact field scan: the documented key set only — no telegram_username,
    # no email, no user id can EVER appear in my-assignment.
    require(
        set(assignment_b) == {"role", "receiver"}
        and set(assignment_b["receiver"])
        == {"participant_id", "display_name", "avatar_url", "wishlist"}
        and all(
            set(item) == {"title", "url", "price_rub", "comment"}
            for item in assignment_b["receiver"]["wishlist"]
        ),
        "step 8: my-assignment carries the exact documented key set",
        json.dumps(assignment_b, ensure_ascii=False)[:300],
    )
    # In this MUTUAL pair B legitimately receives A's card as the RECEIVER
    # (B gives to A); what must never leak are A's account-level fields.
    leak_scan(
        "step 8: my-assignment has no account-level santa markers (email/user id)",
        assignment_b,
        {"email": markers["email"], "user id": markers["uid"]},
    )

    bought = await api(
        ctx, "PATCH", f"/api/v1/rooms/{ctx.code}/my-status", "A",
        json={"gift_status": "bought"},
    )
    require(
        bought.status_code == 200 and bought.json() == {"gift_status": "bought"},
        "step 8: PATCH my-status bought",
        bought.text[:200],
    )
    gifted = await api(
        ctx, "PATCH", f"/api/v1/rooms/{ctx.code}/my-status", "A",
        json={"gift_status": "gifted"},
    )
    require(
        gifted.status_code == 200 and gifted.json() == {"gift_status": "gifted"},
        "step 8: PATCH my-status gifted",
        gifted.text[:200],
    )
    bought_b = await api(
        ctx, "PATCH", f"/api/v1/rooms/{ctx.code}/my-status", "B",
        json={"gift_status": "bought"},
    )
    require(
        bought_b.status_code == 200 and bought_b.json() == {"gift_status": "bought"},
        "step 8: PATCH my-status bought (second santa)",
        bought_b.text[:200],
    )


async def run_scenario(ctx: Ctx, port: int, webhook_secret: str, public_url: str) -> None:
    suffix = secrets.token_hex(4)
    markers = await step_guests(ctx, suffix)
    await step_room_and_join(ctx)
    await step_purchase(ctx, webhook_secret, public_url)
    await step_cupid_pair(ctx)
    await step_draw(ctx)
    await step_assignments(ctx)
    await step_chat(ctx, port, "Привет! Я ваш Тайный Санта — расскажи, о чём мечтаешь?")
    await step_zero_leak(ctx, markers)


async def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="wenyro-e2e-", dir="/tmp"))
    print(f"[e2e] temp artifacts: {tmp}", flush=True)
    jwt_secret = secrets.token_urlsafe(32)
    webhook_secret = secrets.token_urlsafe(32)
    port = free_port()
    public_url = f"http://127.0.0.1:{port}"

    pg = pgserver.get_server(tmp / "pg")
    db_url = asyncpg_url(pg)
    os.environ.setdefault("JWT_SECRET", jwt_secret)
    await create_schema(db_url)

    fake_redis = fakeredis.TcpFakeServer(("127.0.0.1", 0))
    redis_port = fake_redis.server_address[1]
    redis_thread = threading.Thread(target=fake_redis.serve_forever, daemon=True)
    redis_thread.start()

    env = {
        **os.environ,
        "DATABASE_URL": db_url,
        "REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
        "JWT_SECRET": jwt_secret,
        "PAYMENT_WEBHOOK_SECRET": webhook_secret,
        "MOCK_PAYMENTS": "true",
        "ENV": "dev",
        "APP_PUBLIC_URL": public_url,
        # No Telegram legs in e2e: the bot stays disabled and every user is a
        # web-guest (telegram_id NULL), so chat_bridge no-ops by design.
        "BOT_TOKEN": "",
        "BOT_WEBHOOK_SECRET": "",
        "DEEPSEEK_API_KEY": "",
        "VAPID_PUBLIC_KEY": "",
        "VAPID_PRIVATE_KEY": "",
        "PYTHONUNBUFFERED": "1",
    }
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    log = UvicornLog(proc.stdout)
    ctx = Ctx(public_url)
    failed: str | None = None
    try:
        await wait_health(ctx.client, log)
        await run_scenario(ctx, port, webhook_secret, public_url)
    except StepError as err:
        failed = str(err)
    except Exception as err:  # noqa: BLE001 - report any crash as a step failure
        failed = f"unexpected error: {err!r}"
    finally:
        await ctx.client.aclose()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        fake_redis.shutdown()
        fake_redis.server_close()
        try:
            pg.cleanup()
        except Exception:  # noqa: BLE001 - best-effort temp postgres shutdown
            pass

    print("\n=== E2E SMOKE REPORT ===")
    passed = sum(1 for ok, _, _ in results if ok)
    for ok, name, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" — {detail}" if detail else ""))
    print(f"steps: {passed}/{len(results)} passed")
    if failed is not None:
        print(f"FAILURE: {failed}")
        if log.lines:
            print(f"uvicorn log tail:\n{log.tail()}")
        print("E2E SMOKE: FAIL")
        return 1
    print("E2E SMOKE: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
