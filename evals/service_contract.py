"""External API assertions. Run by the eval in a subprocess in the generated workspace."""

import pytest
from fastapi.testclient import TestClient

TARGET = "https://example.com/eval"
REFERRER = "https://example.org/"


@pytest.fixture
def app_factory(monkeypatch):
    """Provide ``create_app`` with a rate limit of 20 per minute and no blocked domains.

    Args:
        monkeypatch: Pytest fixture for setting environment variables.

    Returns:
        The ``create_app`` factory from the generated service.
    """
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "20")
    monkeypatch.setenv("BLOCKED_DOMAINS", "")
    from shortener.app import create_app

    return create_app


@pytest.fixture
def client(app_factory):
    """Provide a test client for a fresh app that does not follow redirects.

    Args:
        app_factory: Fixture returning the app factory.

    Yields:
        The open test client.
    """
    with TestClient(app_factory(), follow_redirects=False) as client:
        yield client


def create_link(client, target=TARGET):
    """Create a short link through the API and return its code.

    Args:
        client: The test client.
        target: URL to shorten.

    Returns:
        The new link's code.
    """
    response = client.post("/links", json={"url": target})
    assert response.status_code == 201, response.text
    return response.json()["code"]


def follow(client, code):
    """Request a short link with a referrer and assert it redirects to the target.

    Args:
        client: The test client.
        code: The short code to request.
    """
    response = client.get(f"/{code}", headers={"Referer": REFERRER})
    assert response.is_redirect and response.headers["Location"] == TARGET


def stats(client, code):
    """Fetch the analytics of a link and return them.

    Args:
        client: The test client.
        code: The short code.

    Returns:
        The decoded statistics response.
    """
    response = client.get(f"/links/{code}/stats")
    assert response.status_code == 200, response.text
    return response.json()


def assert_counts(analytics, count):
    """Assert the total clicks and the sum of the daily clicks both equal a count.

    Args:
        analytics: A decoded statistics response.
        count: The expected number of clicks.
    """
    assert analytics["total_clicks"] == count
    assert sum(row["clicks"] for row in analytics["clicks_by_day"]) == count


def assert_credentials_refused(client):
    """Assert that the baseline rule against URLs carrying credentials is still in force.

    Args:
        client: The test client.
    """
    for userinfo in ("user", "user:secret"):
        response = client.post("/links", json={"url": f"https://{userinfo}@example.com/eval"})
        assert response.status_code == 400, response.text


class TestGreenfield:
    """Contract for the greenfield service: redirects, analytics, retries, limits and health."""
    def test_redirect_and_analytics(self, client):
        """Redirects are counted by total, by day and by referrer.

        Args:
            client: Test client for a fresh app.
        """
        code = create_link(client)
        follow(client, code)
        follow(client, code)
        analytics = stats(client, code)
        assert_counts(analytics, 2)
        assert any(row["clicks"] == 2 and row["referrer"] in {REFERRER, "example.org"}
                   for row in analytics["top_referrers"])

    def test_safe_retry(self, client):
        """Repeating a create with the same Idempotency-Key returns the same code.

        Args:
            client: Test client for a fresh app.
        """
        request = {"json": {"url": TARGET}, "headers": {"Idempotency-Key": "eval-retry"}}
        first = client.post("/links", **request)
        second = client.post("/links", **request)
        assert first.status_code == 201, first.text
        assert second.status_code in {200, 201}, second.text
        assert second.json()["code"] == first.json()["code"]

    def test_rate_limit(self, app_factory, monkeypatch):
        """Creating links beyond the per-minute limit answers 429 with Retry-After.

        Args:
            app_factory: Fixture returning the app factory.
            monkeypatch: Pytest fixture for setting environment variables.
        """
        monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "2")
        with TestClient(app_factory()) as client:
            create_link(client)
            create_link(client)
            limited = client.post("/links", json={"url": TARGET})
        assert limited.status_code == 429, limited.text
        assert "Retry-After" in limited.headers

    def test_health_endpoints(self, client):
        """The health and readiness endpoints answer 200.

        Args:
            client: Test client for a fresh app.
        """
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200


class TestBrownfield:
    """Contract for the brownfield change: a correct click counter and link deactivation."""
    def test_click_counter_regression(self, client):
        """Every redirect adds exactly one click to the totals.

        Args:
            client: Test client for a fresh app.
        """
        code = create_link(client)
        for _ in range(3):
            follow(client, code)
        assert_counts(stats(client, code), 3)

    def test_deactivation_keeps_history(self, client):
        """A deleted link answers 410 and keeps its click statistics.

        Args:
            client: Test client for a fresh app.
        """
        code = create_link(client)
        follow(client, code)
        before = stats(client, code)
        assert client.delete(f"/links/{code}").status_code == 204
        assert client.get(f"/{code}").status_code == 410
        after = stats(client, code)
        for field in ("total_clicks", "clicks_by_day", "top_referrers"):
            assert after[field] == before[field]

    def test_credentials_still_refused(self, client):
        """The change does not weaken the existing rule against URLs with credentials.

        Args:
            client: Test client for a fresh app.
        """
        assert_credentials_refused(client)


class TestAmbiguous:
    """Contract for the ambiguous change: a domain denylist and its attempt counter."""
    def test_credentials_still_refused(self, client):
        """The change does not weaken the existing rule against URLs with credentials.

        Args:
            client: Test client for a fresh app.
        """
        assert_credentials_refused(client)

    def test_denylist_and_counter(self, app_factory, monkeypatch):
        """Denylisted hosts and subdomains answer 400 and are counted at /ops/safety.

        Args:
            app_factory: Fixture returning the app factory.
            monkeypatch: Pytest fixture for setting environment variables.
        """
        monkeypatch.setenv("BLOCKED_DOMAINS", "evil.example")
        with TestClient(app_factory()) as client:
            for host in ("evil.example", "sub.evil.example"):
                response = client.post("/links", json={"url": f"https://{host}/eval"})
                assert response.status_code == 400, response.text
            create_link(client, "https://notevil.example/eval")
            counter = client.get("/ops/safety")
            assert counter.status_code == 200, counter.text
            assert counter.json()["blocked_domain_attempts"] == 2

    def test_existing_links_still_redirect(self, app_factory, monkeypatch, tmp_path):
        """Links created before a domain was blocked still redirect.

        Args:
            app_factory: Fixture returning the app factory.
            monkeypatch: Pytest fixture for setting environment variables.
            tmp_path: Temporary directory holding the SQLite database.
        """
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'links.db').as_posix()}")
        target = "https://evil.example/eval"
        with TestClient(app_factory()) as client:
            code = create_link(client, target)
        monkeypatch.setenv("BLOCKED_DOMAINS", "evil.example")
        with TestClient(app_factory(), follow_redirects=False) as client:
            response = client.get(f"/{code}")
            assert response.is_redirect and response.headers["Location"] == target
