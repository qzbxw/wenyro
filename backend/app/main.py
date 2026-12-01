from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.v1 import api_router, chat
from app.bot import dispatcher
from app.bot.webhook import router as tg_webhook_router
from app.core.config import get_settings
from app.core.database import dispose_engine
from app.core.redis import close_redis
from app.services import notifier, storage

UPLOAD_LIMIT_SLACK_BYTES = 64 * 1024  # multipart boundary/part-header overhead


class UploadSizeLimitMiddleware:
    """Early body-size guard for POST /api/v1/wishlist/upload-image.

    Why: the multipart parser spools the entire body before the endpoint's
    size check runs, so without this guard an authenticated client can push
    arbitrarily many bytes into the parser (bandwidth + spool DoS). Layers:

    1. Content-Length known and > limit -> immediate 413; the body is never
       read and the route handler never runs.
    2. Otherwise this middleware reads the body itself with a hard byte cap
       (it is the only reader): over the limit -> 413 and the app/router are
       never invoked (nothing reaches the multipart parser); under the limit
       -> the buffered body is replayed to the app verbatim. This also covers
       chunked requests without Content-Length. The cap is
       MAX_UPLOAD_BYTES + slack for multipart boundary/part-header overhead;
       the exact 5 MiB file limit is enforced afterwards by the endpoint's
       streaming read.
    """

    PROTECTED = ("/api/v1/wishlist/upload-image",)

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") != "POST"
            or scope.get("path") not in self.PROTECTED
        ):
            await self.app(scope, receive, send)
            return

        limit = storage.MAX_UPLOAD_BYTES + UPLOAD_LIMIT_SLACK_BYTES
        headers = dict(scope.get("headers") or [])
        content_length = headers.get(b"content-length")
        if content_length is not None:
            # Malformed Content-Length must not 500: fall through to the
            # byte-capped read, which protects regardless of the header.
            try:
                if int(content_length.decode()) > limit:
                    await self._413(scope, receive, send)
                    return
            except ValueError:
                pass

        buffered: list[dict] = []
        total = 0
        over_limit = False
        disconnected = False
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                # Client aborted (uvicorn 0.55 emits http.disconnect
                # immediately and REPEATEDLY with no suspension point once the
                # connection is lost). Break on the FIRST disconnect — looping
                # further is a synchronous spin that freezes the event loop.
                disconnected = True
                break
            if message["type"] != "http.request":
                buffered.append(message)
                continue
            body = message.get("body", b"")
            total += len(body)
            if total > limit:
                # Stop reading: the app is never invoked, the rest of the
                # request stream is left unconsumed (server closes it).
                over_limit = True
                break
            buffered.append(message)
            if not message.get("more_body"):
                break
        if disconnected:
            # Client is gone: do not invoke the app (Starlette raises
            # ClientDisconnect if it reads) and do not answer a dead socket.
            return
        if over_limit:
            await self._413(scope, receive, send)
            return

        replay = list(buffered)

        async def replay_receive():
            if replay:
                return replay.pop(0)
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _413(scope, receive, send) -> None:
        from starlette.responses import JSONResponse

        await JSONResponse({"detail": "file_too_large"}, status_code=413)(
            scope, receive, send
        )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Hourly paid-room reminders (Stage 09). Scheduled unconditionally:
    # notify_user no-ops per leg when the bot/push/VAPID are not configured.
    notifier.start_scheduler()
    yield
    await notifier.stop_scheduler()
    await dispatcher.close_bot()
    await close_redis()
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Wenyro API", version="0.1.0", lifespan=lifespan)
    # Middleware order note: the LAST-added middleware is outermost, so
    # UploadSizeLimitMiddleware currently wraps CORS and its 413 responses do
    # NOT carry CORS headers (known minor, deferred — do not "fix" silently).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.add_middleware(UploadSizeLimitMiddleware)
    app.include_router(api_router, prefix="/api/v1")
    # WS routes live on the app root, not under /api/v1 (exact paths like
    # /ws/chat/{thread_id}).
    app.include_router(chat.ws_router)
    # Telegram bot webhook lives on the app root (Telegram posts here directly).
    app.include_router(tg_webhook_router)
    # Local fallback mode only: serve the uploads dir. In S3 mode the bucket
    # is the public source and no /uploads mount exists.
    if settings.s3_endpoint == "":
        directory = storage.uploads_dir(settings)
        directory.mkdir(parents=True, exist_ok=True)
        app.mount(
            "/uploads",
            StaticFiles(directory=directory),
            name="uploads",
        )
    return app


app = create_app()
