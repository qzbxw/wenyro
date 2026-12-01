"""Wishlist request schemas (Stage 06).

Responses are hand-built dicts in app/api/v1/wishlist.py, matching the
field-by-field convention of the rooms stage.
"""

from pydantic import AnyHttpUrl, BaseModel, Field, model_validator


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

    @model_validator(mode="after")
    def non_empty_strings(self) -> "WishlistItemPatch":
        if self.title is not None and not self.title.strip():
            raise ValueError("title_empty")
        if self.url is not None and not self.url.strip():
            raise ValueError("url_empty")
        return self
