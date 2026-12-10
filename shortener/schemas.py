"""API request/response schemas (the public contract, exported to docs/openapi.json)."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

ALIAS_PATTERN = r"^[A-Za-z0-9_-]{3,32}$"


class LinkCreate(BaseModel):
    url: str = Field(..., description="Absolute http(s) URL to shorten.", max_length=2048)
    custom_alias: str | None = Field(
        None, pattern=ALIAS_PATTERN, description="Optional vanity code (3-32 chars, [A-Za-z0-9_-])."
    )
    expires_at: datetime | None = Field(
        None, description="Optional expiry (ISO-8601, must be in the future)."
    )


class LinkOut(BaseModel):
    code: str
    short_url: str
    target_url: str
    created_at: datetime
    expires_at: datetime | None


class DailyClicks(BaseModel):
    day: date
    clicks: int


class ReferrerCount(BaseModel):
    referrer: str
    clicks: int


class LinkStats(BaseModel):
    code: str
    target_url: str
    total_clicks: int
    clicks_by_day: list[DailyClicks]
    top_referrers: list[ReferrerCount]


class ErrorOut(BaseModel):
    detail: str
