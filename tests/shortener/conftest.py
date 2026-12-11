"""Shared fixtures for the shortener tests: settings and a test client."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortener.app import create_app
from shortener.config import Settings


@pytest.fixture
def settings() -> Settings:
    """Provide settings for an in-memory database, a test base URL and a high rate limit."""
    return Settings(database_url="sqlite://", base_url="http://sho.rt", rate_limit_per_minute=1000)


@pytest.fixture
def client(settings: Settings):
    """Provide a test client for a fresh app that does not follow redirects."""
    with TestClient(create_app(settings), follow_redirects=False) as c:
        yield c
