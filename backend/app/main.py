from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.v1 import api_router
from app.core.config import get_settings
from app.core.database import dispose_engine
from app.core.redis import close_redis
from app.services import storage


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    await close_redis()
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Wenyro API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(api_router, prefix="/api/v1")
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
