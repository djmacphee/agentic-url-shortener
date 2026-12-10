from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortener.app import create_app
from shortener.config import Settings


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="sqlite://", base_url="http://sho.rt", rate_limit_per_minute=1000)


@pytest.fixture
def client(settings: Settings):
    with TestClient(create_app(settings), follow_redirects=False) as c:
        yield c
