"""Service configuration, read from environment variables with safe defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get("DATABASE_URL", "sqlite:///./shortener.db")
    )
    base_url: str = field(
        default_factory=lambda: os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
    )
    code_length: int = field(default_factory=lambda: _env_int("CODE_LENGTH", 7))
    rate_limit_per_minute: int = field(
        default_factory=lambda: _env_int("RATE_LIMIT_PER_MINUTE", 60)
    )
    max_url_length: int = 2048
    # Hosts that may never be shortened (internal targets, the service itself).
    blocked_hosts: frozenset[str] = frozenset({"localhost", "metadata.google.internal"})
