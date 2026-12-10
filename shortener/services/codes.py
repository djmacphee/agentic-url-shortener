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
    if length < 4:
        raise ValueError("code length must be >= 4")
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def is_reserved(code: str) -> bool:
    return code.lower() in RESERVED
