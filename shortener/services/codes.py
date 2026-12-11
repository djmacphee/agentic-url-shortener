"""Short-code generation.

Codes are random (not sequential) so they cannot be enumerated: 62^7 is about 3.5e12, and
collisions are handled by the caller retrying on the unique constraint.
"""

from __future__ import annotations

import secrets
import string

ALPHABET = string.digits + string.ascii_letters  # base62
RESERVED = frozenset({"links", "healthz", "readyz", "docs", "openapi", "redoc", "api", "static"})


def generate_code(length: int = 7) -> str:
    """Generate a random base62 short code.

    Args:
        length: Number of characters. Must be at least 4.

    Returns:
        The new code. Uniqueness is not checked here.

    Raises:
        ValueError: `length` is below 4.
    """
    if length < 4:
        raise ValueError("code length must be >= 4")
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def is_reserved(code: str) -> bool:
    """Report whether a code collides with a route or reserved path, ignoring case.

    Args:
        code: Candidate short code or alias.

    Returns:
        True when the code is reserved and must not be issued.
    """
    return code.lower() in RESERVED
