"""Integration tests for the HTTP API (in-memory SQLite, real app wiring)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from shortener.app import create_app
from shortener.config import Settings


def _create(client: TestClient, **body):
    """POST /links for https://example.com/page, with extra JSON fields from `body`."""
    return client.post("/links", json={"url": "https://example.com/page", **body})


def test_create_and_redirect(client: TestClient) -> None:
    """Creating a link returns 201, and its code redirects with 302 and no-store."""
    r = _create(client)
    assert r.status_code == 201
    data = r.json()
    assert data["short_url"] == f"http://sho.rt/{data['code']}"
    assert len(data["code"]) == 7

    redirect = client.get(f"/{data['code']}")
    assert redirect.status_code == 302
    assert redirect.headers["location"] == "https://example.com/page"
    assert redirect.headers["cache-control"] == "no-store"


def test_unknown_code_is_404(client: TestClient) -> None:
    """Unknown codes answer 404 on both the redirect and stats endpoints."""
    assert client.get("/nope123").status_code == 404
    assert client.get("/links/nope123/stats").status_code == 404


def test_custom_alias_and_conflict(client: TestClient) -> None:
    """A custom alias is used as the code, and reusing it answers 409."""
    assert _create(client, custom_alias="my-link").json()["code"] == "my-link"
    assert _create(client, custom_alias="my-link").status_code == 409


def test_reserved_alias_rejected(client: TestClient) -> None:
    """A reserved alias such as healthz answers 409."""
    assert _create(client, custom_alias="healthz").status_code == 409


def test_invalid_alias_pattern_rejected(client: TestClient) -> None:
    """An alias that violates the allowed pattern answers 422."""
    assert _create(client, custom_alias="a b").status_code == 422


def test_unsafe_targets_rejected(client: TestClient) -> None:
    """Non-http, credentialed, loopback, private and blocked-host targets answer 400."""
    for bad in ["javascript:alert(1)", "http://127.0.0.1/admin", "http://10.0.0.5",
                "ftp://example.com", "http://user:pw@example.com", "http://localhost:8000"]:
        r = client.post("/links", json={"url": bad})
        assert r.status_code == 400, bad


def test_expired_link_returns_410(client: TestClient) -> None:
    """A past expiry is refused with 400, and a link stops redirecting with 410 once expired."""
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert _create(client, expires_at=past).status_code == 400  # must be in the future

    soon = (datetime.now(UTC) + timedelta(milliseconds=300)).isoformat()
    code = _create(client, expires_at=soon).json()["code"]
    assert client.get(f"/{code}").status_code == 302
    import time

    time.sleep(0.4)
    assert client.get(f"/{code}").status_code == 410


def test_idempotency_key_replays_same_link(client: TestClient) -> None:
    """A repeated Idempotency-Key replays the first link, and a changed body answers 422."""
    h = {"Idempotency-Key": "abc-123"}
    first = client.post("/links", json={"url": "https://example.com"}, headers=h)
    second = client.post("/links", json={"url": "https://example.com"}, headers=h)
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["code"] == second.json()["code"]

    conflict = client.post("/links", json={"url": "https://other.com"}, headers=h)
    assert conflict.status_code == 422


def test_stats_count_clicks_and_referrers(client: TestClient) -> None:
    """Stats report total clicks, a daily series and referrers, with direct visits as (direct)."""
    code = _create(client).json()["code"]
    client.get(f"/{code}", headers={"Referer": "https://news.site"})
    client.get(f"/{code}", headers={"Referer": "https://news.site"})
    client.get(f"/{code}")

    stats = client.get(f"/links/{code}/stats").json()
    assert stats["total_clicks"] == 3
    assert sum(d["clicks"] for d in stats["clicks_by_day"]) == 3
    assert stats["top_referrers"][0] == {"referrer": "https://news.site", "clicks": 2}
    assert {"referrer": "(direct)", "clicks": 1} in stats["top_referrers"]


def test_stats_endpoint_does_not_count_as_click(client: TestClient) -> None:
    """Reading a link or its stats does not add a click."""
    code = _create(client).json()["code"]
    client.get(f"/links/{code}")
    client.get(f"/links/{code}/stats")
    assert client.get(f"/links/{code}/stats").json()["total_clicks"] == 0


def test_rate_limit_returns_429_with_retry_after() -> None:
    """Requests over the rate limit answer 429 with a Retry-After header."""
    settings = Settings(database_url="sqlite://", rate_limit_per_minute=2)
    with TestClient(create_app(settings)) as c:
        assert _create(c).status_code == 201
        assert _create(c).status_code == 201
        r = _create(c)
        assert r.status_code == 429
        assert int(r.headers["retry-after"]) >= 1


def test_health_and_readiness(client: TestClient) -> None:
    """The health and readiness endpoints report ok and ready."""
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}


def test_openapi_contract_lists_core_paths(client: TestClient) -> None:
    """The OpenAPI document lists every core path."""
    paths = client.get("/openapi.json").json()["paths"]
    for p in ["/links", "/links/{code}", "/links/{code}/stats", "/{code}", "/healthz", "/readyz"]:
        assert p in paths


def test_home_page_is_served_and_calls_the_links_api(client) -> None:
    """The home page is HTML with a URL box and a menu, and it is not part of the API schema."""
    resp = client.get("/")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html")
    assert 'id="url"' in resp.text and 'href="/docs"' in resp.text and "/links" in resp.text
    assert "/" not in client.get("/openapi.json").json()["paths"]


def test_self_redirect_to_service_base_host_rejected(client: TestClient) -> None:
    """Shortening a URL pointing back at the service's own base_url host answers 400."""
    r = client.post("/links", json={"url": "http://sho.rt/loop"})
    assert r.status_code == 400


def test_long_referer_and_user_agent_are_truncated(client: TestClient) -> None:
    """Overlong Referer and User-Agent headers are truncated to 512 chars on click recording."""
    code = _create(client).json()["code"]
    long_ref = "https://example.com/" + "r" * 800
    long_ua = "Agent/" + "u" * 800
    r = client.get(f"/{code}", headers={"Referer": long_ref, "User-Agent": long_ua})
    assert r.status_code == 302
    stats = client.get(f"/links/{code}/stats").json()
    assert stats["total_clicks"] == 1
    assert len(stats["top_referrers"][0]["referrer"]) == 512


def test_idempotency_race_replays_winning_link() -> None:
    """A concurrent duplicate Idempotency-Key IntegrityError replays the winning link safely."""
    from shortener.db import Base, make_engine, make_session_factory
    from shortener.models import IdempotencyRecord, Link
    from shortener.schemas import LinkCreate
    from shortener.services import links as link_svc

    settings = Settings(database_url="sqlite://", base_url="http://sho.rt")
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)

    with factory() as setup_sess:
        winner, created = link_svc.create_link(
            setup_sess, LinkCreate(url="https://example.com/race"), settings, "race-key"
        )
        assert created

    with factory() as race_sess:
        orig_get = race_sess.get
        skipped_once = False

        def stale_get(entity, ident, *args, **kwargs):
            """Simulate a concurrent read that missed the just-committed IdempotencyRecord."""
            nonlocal skipped_once
            if entity is IdempotencyRecord and not skipped_once:
                skipped_once = True
                return None
            return orig_get(entity, ident, *args, **kwargs)

        race_sess.get = stale_get  # type: ignore[method-assign]
        replayed, created2 = link_svc.create_link(
            race_sess, LinkCreate(url="https://example.com/race"), settings, "race-key"
        )
        assert not created2 and replayed.code == winner.code

        # Conflict on race with a different body must raise IdempotencyConflictError, not 500.
        skipped_once = False
        try:
            link_svc.create_link(
                race_sess, LinkCreate(url="https://example.com/other"), settings, "race-key"
            )
            raise AssertionError("expected IdempotencyConflictError")
        except link_svc.IdempotencyConflictError:
            pass
        assert race_sess.query(Link).count() == 1
    engine.dispose()
