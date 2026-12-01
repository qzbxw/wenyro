"""Wishlist request schemas (Stage 06).

Responses are hand-built dicts in app/api/v1/wishlist.py, matching the
field-by-field convention of the rooms stage.
"""

from urllib.parse import urlparse

from pydantic import AnyHttpUrl, BaseModel, Field, field_validator, model_validator


def _http_url(value: str, field: str) -> str:
    # Only absolute http/https URLs: anything else (javascript:, data:, ftp:,
    # protocol-relative //, plain text) is a stored-XSS / scheme-confusion
    # vector for the frontend and is rejected with 422.
    stripped = value.strip()
    parsed = urlparse(stripped)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{field}_unsupported_scheme")
    return stripped


class ParseUrlRequest(BaseModel):
    # AnyHttpUrl restricts schemes to http/https at validation time -> 422
    # for ftp:/javascript:/etc. before any network or DNS work happens.
    url: AnyHttpUrl


class WishlistItemCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=1024)
    price_rub: int | None = Field(default=None, ge=0)
    image_url: str | None = Field(default=None, max_length=512)
    comment: str | None = None
    room_code: str | None = None
    sort_order: int = 0

    @field_validator("url")
    @classmethod
    def url_must_be_http(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return _http_url(v, "url")

    @field_validator("image_url")
    @classmethod
    def image_url_http_or_local_upload(cls, v: str | None) -> str | None:
        if v is None:
            return None
        # image_url may also be one of our own Stage 06 storage paths
        # (/uploads/<uuid>.webp from the local fallback).
        if v.strip().startswith("/uploads/"):
            return v.strip()
        return _http_url(v, "image_url")

    @model_validator(mode="after")
    def title_or_url(self) -> "WishlistItemCreate":
        # A wish must carry at least one of: a title or a link (title becomes
        # optional only when the URL is present and can be fetched later).
        if (self.title is None or not self.title.strip()) and (
            self.url is None or not self.url.strip()
        ):
            raise ValueError("title_or_url_required")
        return self


class WishlistItemPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, max_length=1024)
    price_rub: int | None = Field(default=None, ge=0)
    image_url: str | None = Field(default=None, max_length=512)
    comment: str | None = None
    sort_order: int | None = None

    @field_validator("url")
    @classmethod
    def url_must_be_http(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return _http_url(v, "url")

    @field_validator("image_url")
    @classmethod
    def image_url_http_or_local_upload(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if v.strip().startswith("/uploads/"):
            return v.strip()
        return _http_url(v, "image_url")

    @model_validator(mode="after")
    def non_empty_strings(self) -> "WishlistItemPatch":
        if self.title is not None and not self.title.strip():
            raise ValueError("title_empty")
        if self.url is not None and not self.url.strip():
            raise ValueError("url_empty")
        return self

    @model_validator(mode="after")
    def reject_explicit_null_for_not_null_columns(self) -> "WishlistItemPatch":
        # Same bug class as Stage 03's PATCH /me fix (a2b809a): title and
        # sort_order are NOT NULL in wishlist_items; an explicit JSON null
        # would blow up at commit with a 500, so reject it here (422).
        # Nullable columns (url, price_rub, image_url, comment) accept null
        # and clear the field.
        for field in ("title", "sort_order"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self
