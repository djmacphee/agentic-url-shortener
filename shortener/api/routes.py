"""HTTP routes."""

from __future__ import annotations

import math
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


def get_session(request: Request):
    yield from request.app.state.session_scope()


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def _to_out(link: Link, settings: Settings) -> LinkOut:
    return LinkOut(
        code=link.code,
        short_url=f"{settings.base_url}/{link.code}",
        target_url=link.target_url,
        created_at=link.created_at,
        expires_at=link.expires_at,
    )


def _rate_limit(request: Request) -> None:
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
    try:
        return _to_out(links.get_link(session, code), settings)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc


@router.get("/links/{code}/stats", response_model=LinkStats, responses={404: {"model": ErrorOut}})
def get_stats(code: str, session: SessionDep) -> LinkStats:
    try:
        link = links.get_link(session, code)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc
    return analytics.link_stats(session, link)


@router.get("/healthz", tags=["ops"])
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", tags=["ops"])
def readyz(session: SessionDep) -> dict[str, str]:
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
    try:
        link = links.resolve(session, code)
    except links.LinkError as exc:
        raise HTTPException(exc.status_code, detail=str(exc)) from exc
    links.record_click(
        session, link, request.headers.get("referer"), request.headers.get("user-agent")
    )
    return RedirectResponse(link.target_url, status_code=status.HTTP_302_FOUND,
                            headers={"Cache-Control": "no-store"})
