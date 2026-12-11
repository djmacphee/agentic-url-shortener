"""API request/response schemas (the public contract, exported to docs/openapi.json)."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

ALIAS_PATTERN = r"^[A-Za-z0-9_-]{3,32}$"


class LinkCreate(BaseModel):
    """Request body for creating a short link.

    Attributes:
        url: Absolute http(s) URL to shorten.
        custom_alias: Optional vanity code, 3-32 characters from `[A-Za-z0-9_-]`.
        expires_at: Optional future expiry time.
    """

    url: str = Field(..., description="Absolute http(s) URL to shorten.", max_length=2048)
    custom_alias: str | None = Field(
        None, pattern=ALIAS_PATTERN, description="Optional vanity code (3-32 chars, [A-Za-z0-9_-])."
    )
    expires_at: datetime | None = Field(
        None, description="Optional expiry (ISO-8601, must be in the future)."
    )


class LinkOut(BaseModel):
    """Response body describing a short link.

    Attributes:
        code: The short code.
        short_url: Full short URL (base URL plus code).
        target_url: URL the code redirects to.
        created_at: When the link was created.
        expires_at: When the link expires, or None.
    """

    code: str
    short_url: str
    target_url: str
    created_at: datetime
    expires_at: datetime | None


class DailyClicks(BaseModel):
    """Click count for one calendar day.

    Attributes:
        day: The calendar day.
        clicks: Number of clicks recorded on that day.
    """

    day: date
    clicks: int


class ReferrerCount(BaseModel):
    """Click count for one referrer.

    Attributes:
        referrer: Referer header value, or "(direct)" when none was sent.
        clicks: Number of clicks that came from that referrer.
    """

    referrer: str
    clicks: int


class LinkStats(BaseModel):
    """Response body with click analytics for one link.

    Attributes:
        code: The short code.
        target_url: URL the code redirects to.
        total_clicks: Total redirects served, from the link's counter.
        clicks_by_day: Clicks grouped by day, oldest first.
        top_referrers: Most frequent referrers, highest first.
    """

    code: str
    target_url: str
    total_clicks: int
    clicks_by_day: list[DailyClicks]
    top_referrers: list[ReferrerCount]


class ErrorOut(BaseModel):
    """Error response body.

    Attributes:
        detail: Human-readable description of what went wrong.
    """

    detail: str
