"""Persistence model.

Link        one short code -> one target URL, optional expiry.
Click       one row per successful redirect (raw analytics events).
Idempotency remembers POST /links results per Idempotency-Key so client retries are safe.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from shortener.db import Base


def utcnow() -> datetime:
    """Return the current time as a timezone-aware UTC datetime.

    Returns:
        The current UTC time.
    """
    return datetime.now(UTC)


class Link(Base):
    """A short code that redirects to one target URL, with an optional expiry.

    Attributes:
        id: Primary key.
        code: Unique short code (or custom alias) used in the short URL.
        target_url: Absolute http(s) URL the code redirects to.
        created_at: When the link was created (UTC).
        expires_at: When the link stops redirecting, or None if it never expires.
        click_count: Number of redirects served; incremented atomically in SQL.
        clicks: Click events recorded for this link; deleted with the link.
    """

    __tablename__ = "links"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    target_url: Mapped[str] = mapped_column(String(2048))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    click_count: Mapped[int] = mapped_column(Integer, default=0)

    clicks: Mapped[list[Click]] = relationship(back_populates="link", cascade="all, delete-orphan")

    def is_expired(self, now: datetime | None = None) -> bool:
        """Report whether the link has passed its expiry time.

        Args:
            now: Time to compare against. Defaults to the current UTC time.

        Returns:
            True when `expires_at` is set and `now` is at or after it.
        """
        if self.expires_at is None:
            return False
        expires = self.expires_at
        if expires.tzinfo is None:  # SQLite drops tzinfo; values are stored as UTC.
            expires = expires.replace(tzinfo=UTC)
        return (now or utcnow()) >= expires


class Click(Base):
    """One successful redirect, kept as a raw analytics event.

    Attributes:
        id: Primary key.
        link_id: Id of the link that was followed.
        ts: When the redirect happened (UTC).
        referrer: Referer header of the request, or None when absent.
        user_agent: User-Agent header of the request, or None when absent.
        link: The link this click belongs to.
    """

    __tablename__ = "clicks"
    __table_args__ = (Index("ix_clicks_link_ts", "link_id", "ts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    link_id: Mapped[int] = mapped_column(ForeignKey("links.id", ondelete="CASCADE"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    referrer: Mapped[str | None] = mapped_column(String(512), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(512), nullable=True)

    link: Mapped[Link] = relationship(back_populates="clicks")


class IdempotencyRecord(Base):
    """The outcome of a create-link request, stored under its Idempotency-Key.

    Attributes:
        key: The client-supplied Idempotency-Key header value (primary key).
        request_hash: SHA-256 of the request body, used to detect key reuse with a new body.
        link_code: Code of the link the original request created.
        created_at: When the record was written (UTC).
    """

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    link_code: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
