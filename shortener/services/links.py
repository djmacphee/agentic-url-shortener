"""Link lifecycle: create (with idempotency), resolve, record clicks."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shortener.config import Settings
from shortener.models import Click, IdempotencyRecord, Link, utcnow
from shortener.schemas import LinkCreate
from shortener.services.codes import generate_code, is_reserved
from shortener.services.url_validation import validate_target_url

MAX_CODE_ATTEMPTS = 5


class LinkError(Exception):
    status_code = 400


class AliasTakenError(LinkError):
    status_code = 409


class IdempotencyConflictError(LinkError):
    status_code = 422


class LinkNotFoundError(LinkError):
    status_code = 404


class LinkExpiredError(LinkError):
    status_code = 410


def _request_hash(payload: LinkCreate) -> str:
    body = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def _normalise_expiry(expires_at: datetime | None) -> datetime | None:
    if expires_at is None:
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= utcnow():
        raise LinkError("expires_at must be in the future")
    return expires_at


def create_link(
    session: Session, payload: LinkCreate, settings: Settings, idempotency_key: str | None = None
) -> tuple[Link, bool]:
    """Create a link. Returns (link, created). created=False means an idempotent replay."""
    req_hash = _request_hash(payload)
    if idempotency_key:
        prior = session.get(IdempotencyRecord, idempotency_key)
        if prior is not None:
            if prior.request_hash != req_hash:
                raise IdempotencyConflictError("Idempotency-Key reused with a different request")
            link = session.scalar(select(Link).where(Link.code == prior.link_code))
            if link is not None:
                return link, False

    target = validate_target_url(
        payload.url, max_length=settings.max_url_length, blocked_hosts=settings.blocked_hosts
    )
    expires_at = _normalise_expiry(payload.expires_at)

    if payload.custom_alias is not None:
        if is_reserved(payload.custom_alias):
            raise AliasTakenError("alias is reserved")
        candidates = [payload.custom_alias]
    else:
        candidates = [generate_code(settings.code_length) for _ in range(MAX_CODE_ATTEMPTS)]

    for code in candidates:
        link = Link(code=code, target_url=target, expires_at=expires_at)
        session.add(link)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            continue
        if idempotency_key:
            session.add(
                IdempotencyRecord(key=idempotency_key, request_hash=req_hash, link_code=code)
            )
        session.commit()
        return link, True

    if payload.custom_alias is not None:
        raise AliasTakenError("alias already in use")
    raise LinkError("could not allocate a unique code, retry")  # pragma: no cover


def get_link(session: Session, code: str) -> Link:
    link = session.scalar(select(Link).where(Link.code == code))
    if link is None:
        raise LinkNotFoundError("link not found")
    return link


def resolve(session: Session, code: str) -> Link:
    link = get_link(session, code)
    if link.is_expired():
        raise LinkExpiredError("link has expired")
    return link


def record_click(
    session: Session, link: Link, referrer: str | None, user_agent: str | None
) -> None:
    """Append a click event and bump the counter atomically (no read-modify-write race)."""
    session.add(Click(link_id=link.id, referrer=(referrer or None), user_agent=user_agent))
    session.execute(
        update(Link).where(Link.id == link.id).values(click_count=Link.click_count + 1)
    )
    session.commit()
