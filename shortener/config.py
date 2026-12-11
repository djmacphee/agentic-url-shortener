"""Service configuration, read from environment variables with safe defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_int(name: str, default: int) -> int:
    """Read an integer from an environment variable.

    Args:
        name: Environment variable name.
        default: Value used when the variable is unset or empty.

    Returns:
        The variable parsed as an integer, or `default`. A non-numeric value raises
        ValueError.
    """
    raw = os.environ.get(name)
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    """Immutable service configuration.

    Defaults come from environment variables, read when an instance is created. Tests pass
    explicit values instead.

    Attributes:
        database_url: SQLAlchemy URL (env `DATABASE_URL`, default a local SQLite file).
        base_url: Public base URL used to build short links, without a trailing slash (env
            `BASE_URL`).
        code_length: Length of generated short codes (env `CODE_LENGTH`, default 7).
        rate_limit_per_minute: Create-link requests allowed per client per minute (env
            `RATE_LIMIT_PER_MINUTE`, default 60).
        max_url_length: Longest target URL accepted, in characters.
        blocked_hosts: Hostnames that may never be shortened.
    """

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
