"""Image upload service: validate, Pillow-decode, convert to WebP, store.

Two storage backends selected by settings.s3_endpoint:
- "" (default, dev/autotests): local fallback under `{TEMP}/wenyro_uploads`,
  served by the conditional /uploads static mount (app/main.py).
- any non-empty value: boto3 S3-compatible client, created lazily on first
  upload and cached; the secret key is never logged or returned.

Processing rules (Stage 06 brief, verbatim):
- input <= 5 MiB, content type/extension in {jpeg, png, webp};
- decode via Pillow (rejects non-images);
- convert to WebP quality ~85, longest side downscaled to <= 800px
  (never upscaled);
- deterministic filename `<uuid4hex>.webp`.

Errors surface as HTTPException (413/415) so malformed bytes never become 500.
"""

import io
import tempfile
import uuid
from pathlib import Path

from fastapi import HTTPException
from PIL import Image, ImageFile

from app.core.config import Settings, get_settings

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_SIDE_PX = 800
WEBP_QUALITY = 85
ALLOWED_TYPES = {"image/jpeg", "image/png", "image/webp"}
ALLOWED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}

# Truncated images must raise (-> 415), not load partially.
ImageFile.LOAD_TRUNCATED_IMAGES = False

LOCAL_SUBDIR = "wenyro_uploads"


def uploads_dir(settings: Settings | None = None) -> Path:
    """Local fallback directory ({TEMP}/wenyro_uploads)."""
    return Path(tempfile.gettempdir()) / LOCAL_SUBDIR


def _content_type_allowed(content_type: str | None, filename: str | None) -> bool:
    if content_type and content_type.lower() in ALLOWED_TYPES:
        return True
    if filename:
        suffix = Path(filename).suffix.lower()
        # ".jpg" is a jpeg synonym; any other extension is not in the allowlist.
        return suffix in ALLOWED_SUFFIXES
    return False


def _normalize_mode(image: Image.Image) -> Image.Image:
    """WebP-safe mode: keep alpha when present, otherwise plain RGB."""
    has_alpha = image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    )
    return image.convert("RGBA" if has_alpha else "RGB")


def process_image(content: bytes) -> bytes:
    """Decode, downscale to <=800px longest side, re-encode as WebP.

    Raises HTTPException 415 on any Pillow decode failure.
    """
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            image = _normalize_mode(image)
            w, h = image.size
            longest = max(w, h)
            if longest > MAX_SIDE_PX:
                scale = MAX_SIDE_PX / longest
                image = image.resize(
                    (max(1, round(w * scale)), max(1, round(h * scale))),
                    Image.LANCZOS,
                )
            out = io.BytesIO()
            image.save(out, format="WEBP", quality=WEBP_QUALITY)
            return out.getvalue()
    except HTTPException:
        raise
    except Exception as exc:  # malformed bytes, truncated, non-image: never 500
        raise HTTPException(status_code=415, detail="invalid_image") from exc


def _local_url(name: str) -> str:
    return f"/uploads/{name}"


def _s3_url(settings: Settings, name: str) -> str:
    endpoint = settings.s3_endpoint.rstrip("/")
    return f"{endpoint}/{settings.s3_bucket}/{name}"


_S3_CLIENT_CACHE = None


def _s3_client(settings: Settings):
    """Lazy, cached boto3 client — created only when S3 is configured."""
    global _S3_CLIENT_CACHE
    if _S3_CLIENT_CACHE is None:
        import boto3  # lazy import: local-mode tests never pay for botocore

        _S3_CLIENT_CACHE = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        )
    return _S3_CLIENT_CACHE


def save_image(content: bytes, settings: Settings | None = None) -> str:
    """Store processed WebP bytes; return the public URL for the stored file."""
    settings = settings or get_settings()
    name = f"{uuid.uuid4().hex}.webp"
    if settings.s3_endpoint == "":
        directory = uploads_dir(settings)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / name).write_bytes(content)
        return _local_url(name)
    bucket = settings.s3_bucket
    _s3_client(settings).put_object(Bucket=bucket, Key=name, Body=content)
    return _s3_url(settings, name)


def save_upload(content: bytes, content_type: str | None, filename: str | None) -> str:
    """Full upload pipeline: size/type checks, WebP processing, storage."""
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="file_too_large")
    if not _content_type_allowed(content_type, filename):
        raise HTTPException(status_code=415, detail="unsupported_media_type")
    webp = process_image(content)
    return save_image(webp)
