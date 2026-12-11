"""HTTP routes."""

from __future__ import annotations

import math
from collections.abc import Iterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from shortener.config import Settings
from shortener.models import Link
from shortener.schemas import ErrorOut, LinkCreate, LinkOut, LinkStats
from shortener.services import analytics, links
from shortener.services.url_validation import UnsafeURLError

router = APIRouter()


def get_session(request: Request) -> Iterator[Session]:
    """Provide one database session per request as a FastAPI dependency.

    The session is yielded to the route and closed when the request finishes.

    Args:
        request: The incoming request, used to reach the application's session scope.

    Yields:
        An open session, closed once the request has been answered.
    """
    yield from request.app.state.session_scope()


def get_settings(request: Request) -> Settings:
    """Provide the application settings as a FastAPI dependency.

    Args:
        request: The incoming request, used to reach `app.state`.

    Returns:
        The settings the application was created with.
    """
    return request.app.state.settings


SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def _to_out(link: Link, settings: Settings) -> LinkOut:
    """Convert a link row to its API response model.

    Args:
        link: The link to convert.
        settings: Settings supplying the base URL for the short URL.

    Returns:
        The response model, including the full short URL.
    """
    return LinkOut(
        code=link.code,
        short_url=f"{settings.base_url}/{link.code}",
        target_url=link.target_url,
        created_at=link.created_at,
        expires_at=link.expires_at,
    )


def _rate_limit(request: Request) -> None:
    """Enforce the per-client rate limit as a route dependency.

    Args:
        request: The incoming request. Clients are keyed by remote host.

    Raises:
        HTTPException: 429 with a Retry-After header when the client has no tokens left.
    """
    client = request.client.host if request.client else "unknown"
    allowed, retry_after = request.app.state.limiter.acquire(client)
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="rate limit exceeded",
            headers={"Retry-After": str(math.ceil(retry_after))},
        )


@router.post(
    "/links",
    response_model=LinkOut,
    status_code=status.HTTP_201_CREATED,
    responses={400: {"model": ErrorOut}, 409: {"model": ErrorOut}, 422: {"model": ErrorOut},
               429: {"model": ErrorOut}},
    dependencies=[Depends(_rate_limit)],
)
def create_link(
    payload: LinkCreate,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    idempotency_key: Annotated[str | None, Header(max_length=128)] = None,
) -> LinkOut:
    """Create a short link, or replay the earlier result for a repeated Idempotency-Key.

    Responds 201 with the new link, or 200 with the existing link when the same
    Idempotency-Key and body were already used. Rate limited per client.

    Args:
        payload: The validated request body.
        response: Response object, used to downgrade the status to 200 on a replay.
        session: Database session.
        settings: Service settings.
        idempotency_key: Optional Idempotency-Key header (up to 128 characters).

    Returns:
        The created or replayed link.

    Raises:
        HTTPException: 400 for an unsafe URL or invalid expiry, 409 when the alias is taken
            or reserved, 422 when the key was reused with a different body, and 429 when the
            rate limit is exceeded.
    """
    try:
        link, created = links.create_link(session, payload, settings, idempotency_key)
    except UnsafeURLError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc
    if not created:
        response.status_code = status.HTTP_200_OK
    return _to_out(link, settings)


@router.get("/links/{code}", response_model=LinkOut, responses={404: {"model": ErrorOut}})
def get_link(code: str, session: SessionDep, settings: SettingsDep) -> LinkOut:
    """Return the details of one short link without counting a click.

    Args:
        code: The short code.
        session: Database session.
        settings: Service settings.

    Returns:
        The link, with status 200.

    Raises:
        HTTPException: 404 when the code is unknown.
    """
    try:
        return _to_out(links.get_link(session, code), settings)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc


@router.get("/links/{code}/stats", response_model=LinkStats, responses={404: {"model": ErrorOut}})
def get_stats(code: str, session: SessionDep) -> LinkStats:
    """Return click analytics for one link, with status 200.

    Args:
        code: The short code.
        session: Database session.

    Returns:
        Total clicks, clicks per day and top referrers.

    Raises:
        HTTPException: 404 when the code is unknown.
    """
    try:
        link = links.get_link(session, code)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc
    return analytics.link_stats(session, link)


@router.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    """Report liveness: the process is up and serving requests (status 200).

    Returns:
        A body of `{"status": "ok"}`.
    """
    return {"status": "ok"}


@router.get("/readyz", tags=["ops"])
def readyz(session: SessionDep) -> dict[str, str]:
    """Report readiness: the database answers a trivial query (status 200).

    Args:
        session: Database session.

    Returns:
        A body of `{"status": "ready"}`.

    Raises:
        HTTPException: 503 when the database query fails.
    """
    try:
        session.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - exercised only when the DB is down
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail="database unavailable"
        ) from exc
    return {"status": "ready"}


@router.get(
    "/{code}",
    status_code=status.HTTP_302_FOUND,
    responses={404: {"model": ErrorOut}, 410: {"model": ErrorOut}},
    response_class=RedirectResponse,
)
def redirect(code: str, request: Request, session: SessionDep) -> RedirectResponse:
    """Redirect a short code to its target URL and record the click.

    Answers 302 with `Cache-Control: no-store` so every visit is counted. The Referer and
    User-Agent headers are stored with the click.

    Args:
        code: The short code.
        request: The incoming request, read for Referer and User-Agent.
        session: Database session.

    Returns:
        A 302 redirect to the target URL.

    Raises:
        HTTPException: 404 when the code is unknown, 410 when the link has expired.
    """
    try:
        link = links.resolve(session, code)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc
    links.record_click(
        session, link, request.headers.get("referer"), request.headers.get("user-agent")
    )
    return RedirectResponse(link.target_url, status_code=status.HTTP_302_FOUND,
                            headers={"Cache-Control": "no-store"})
