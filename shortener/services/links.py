"""Link lifecycle: create (with idempotency), resolve, record clicks."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shortener.config import Settings
from shortener.models import Click, IdempotencyRecord, Link, utcnow
from shortener.schemas import LinkCreate
from shortener.services.codes import generate_code, is_reserved
from shortener.services.url_validation import validate_target_url

MAX_CODE_ATTEMPTS = 5
MAX_HEADER_LEN = 512


class LinkError(Exception):
    """Base class for link failures that map to an HTTP error response.

    Raised directly for an invalid expiry or when no unique code could be allocated.
    Maps to HTTP 400.

    Attributes:
        status_code: HTTP status the API reports for this error.
    """

    status_code = 400


class AliasTakenError(LinkError):
    """Raised when a custom alias is reserved or already in use. Maps to HTTP 409."""

    status_code = 409


class IdempotencyConflictError(LinkError):
    """Raised when an Idempotency-Key is reused with a different request body.

    Maps to HTTP 422.
    """

    status_code = 422


class LinkNotFoundError(LinkError):
    """Raised when no link exists for a code. Maps to HTTP 404."""

    status_code = 404


class LinkExpiredError(LinkError):
    """Raised when a link exists but has passed its expiry time. Maps to HTTP 410."""

    status_code = 410


def _request_hash(payload: LinkCreate) -> str:
    """Hash a create-link request so idempotent replays can be compared.

    Args:
        payload: The request body.

    Returns:
        Hex SHA-256 of the canonical JSON form of the body.
    """
    body = json.dumps(payload.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def _normalise_expiry(expires_at: datetime | None) -> datetime | None:
    """Make an expiry timezone-aware and check that it lies in the future.

    Args:
        expires_at: Requested expiry, or None. Naive values are treated as UTC.

    Returns:
        The aware expiry, or None when no expiry was requested.

    Raises:
        LinkError: The expiry is not in the future.
    """
    if expires_at is None:
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= utcnow():
        raise LinkError("expires_at must be in the future")
    return expires_at


def _effective_blocked_hosts(settings: Settings) -> frozenset[str]:
    """Return blocked hosts plus the service's own base URL host to prevent redirect loops.

    Args:
        settings: Service settings supplying `blocked_hosts` and `base_url`.

    Returns:
        Lower-case set of hostnames that must not be shortened.
    """
    base_host = (urlsplit(settings.base_url).hostname or "").lower()
    return settings.blocked_hosts | ({base_host} if base_host else frozenset())


def _generate_candidates(code_length: int) -> list[str]:
    """Generate up to MAX_CODE_ATTEMPTS non-reserved random candidate codes.

    Args:
        code_length: Length of each generated code.

    Returns:
        List of candidate codes that do not collide with reserved route names.
    """
    candidates: list[str] = []
    for _ in range(MAX_CODE_ATTEMPTS * 4):
        code = generate_code(code_length)
        if not is_reserved(code):
            candidates.append(code)
            if len(candidates) == MAX_CODE_ATTEMPTS:
                break
    return candidates


def _resolve_idempotent(
    session: Session, idempotency_key: str, req_hash: str
) -> Link | None:
    """Look up an earlier idempotent request and return its link if still present.

    Args:
        session: Open database session.
        idempotency_key: Client-supplied Idempotency-Key header value.
        req_hash: SHA-256 of the current request payload.

    Returns:
        The previously created link, or None when the key has not been recorded (or its
        orphaned record was removed).

    Raises:
        IdempotencyConflictError: The key was used earlier with a different request body.
    """
    prior = session.get(IdempotencyRecord, idempotency_key)
    if prior is None:
        return None
    if prior.request_hash != req_hash:
        raise IdempotencyConflictError("Idempotency-Key reused with a different request")
    link = session.scalar(select(Link).where(Link.code == prior.link_code))
    if link is None:
        session.delete(prior)
        session.flush()
        return None
    return link


def create_link(
    session: Session, payload: LinkCreate, settings: Settings, idempotency_key: str | None = None
) -> tuple[Link, bool]:
    """Create a short link, or return the existing one for a repeated idempotent request.

    The target URL is validated before anything is written. Without a custom alias, random
    non-reserved codes are tried up to MAX_CODE_ATTEMPTS times until one is unused. Concurrent
    duplicate idempotency keys resolve safely to the winning link (or 422 on body conflict).
    The session is committed on success.

    Args:
        session: Open database session.
        payload: The validated request body.
        settings: Service settings (code length, URL limit, blocked hosts, base URL).
        idempotency_key: Optional key. A repeat with the same body returns the first link.

    Returns:
        A pair of (link, created). `created` is False when the link came from an earlier
        request with the same idempotency key.

    Raises:
        AliasTakenError: The custom alias is reserved or already in use.
        LinkError: The expiry is not in the future, or no unique code could be allocated.
        IntegrityError: The idempotency record could not be stored and no earlier link won.

    An `IdempotencyConflictError` is raised when the key was used earlier with a different body,
    and an `UnsafeURLError` from URL validation when the target is not an allowed http(s) address.
    """
    req_hash = _request_hash(payload)
    if idempotency_key:
        existing = _resolve_idempotent(session, idempotency_key, req_hash)
        if existing is not None:
            return existing, False

    blocked_hosts = _effective_blocked_hosts(settings)
    target = validate_target_url(
        payload.url, max_length=settings.max_url_length, blocked_hosts=blocked_hosts
    )
    expires_at = _normalise_expiry(payload.expires_at)

    if payload.custom_alias is not None:
        if is_reserved(payload.custom_alias):
            raise AliasTakenError("alias is reserved")
        candidates = [payload.custom_alias]
    else:
        candidates = _generate_candidates(settings.code_length)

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
            try:
                session.flush()
            except IntegrityError:
                session.rollback()
                winner = _resolve_idempotent(session, idempotency_key, req_hash)
                if winner is not None:
                    return winner, False
                raise
        session.commit()
        return link, True

    if payload.custom_alias is not None:
        raise AliasTakenError("alias already in use")
    raise LinkError("could not allocate a unique code, retry")  # pragma: no cover


def get_link(session: Session, code: str) -> Link:
    """Look up a link by its code, whether or not it has expired.

    Args:
        session: Open database session.
        code: The short code.

    Returns:
        The matching link.

    Raises:
        LinkNotFoundError: No link has this code.
    """
    link = session.scalar(select(Link).where(Link.code == code))
    if link is None:
        raise LinkNotFoundError("link not found")
    return link


def resolve(session: Session, code: str) -> Link:
    """Look up a link that is allowed to redirect right now.

    Args:
        session: Open database session.
        code: The short code.

    Returns:
        The matching, unexpired link. `LinkNotFoundError` propagates when no link has this
        code.

    Raises:
        LinkExpiredError: The link has passed its expiry time.
    """
    link = get_link(session, code)
    if link.is_expired():
        raise LinkExpiredError("link has expired")
    return link


def record_click(
    session: Session, link: Link, referrer: str | None, user_agent: str | None
) -> None:
    """Record a click and bump the link's counter in one atomic SQL update.

    The counter is incremented in SQL, so concurrent clicks cannot lose updates. Long header
    values are truncated to `MAX_HEADER_LEN` so strict database backends (such as Postgres) do
    not fail redirects with a length error. The session is committed.

    Args:
        session: Open database session.
        link: The link that was followed.
        referrer: Referer header value; empty becomes None and values over 512 chars are trimmed.
        user_agent: User-Agent header value, or None; values over 512 chars are trimmed.
    """
    if referrer is not None:
        referrer = referrer[:MAX_HEADER_LEN]
    if user_agent is not None:
        user_agent = user_agent[:MAX_HEADER_LEN]
    session.add(Click(link_id=link.id, referrer=(referrer or None), user_agent=user_agent))
    session.execute(
        update(Link).where(Link.id == link.id).values(click_count=Link.click_count + 1)
    )
    session.commit()
