"""Per-client token-bucket rate limiting for write endpoints.

In-memory by design: correct for a single instance. Running several instances needs a shared store
such as Redis. That limitation is documented in docs/ENGINEERING_SUMMARY.md.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class _Bucket:
    """Token balance of one client.

    Attributes:
        tokens: Tokens currently available, possibly fractional.
        updated: Clock reading when `tokens` was last refreshed.
    """

    tokens: float
    updated: float


class TokenBucketLimiter:
    """Thread-safe token-bucket limiter with one bucket per client key.

    Each bucket starts full, holds up to `per_minute` tokens and refills continuously.

    Args:
        per_minute: Requests allowed per minute; values below 1 are treated as 1.
        clock: Monotonic clock returning seconds. Replaced in tests.

    Attributes:
        capacity: Maximum tokens per bucket.
        refill_per_sec: Tokens added to a bucket each second.
    """

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.capacity = float(max(per_minute, 1))
        self.refill_per_sec = self.capacity / 60.0
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def acquire(self, key: str) -> tuple[bool, float]:
        """Take one token from the client's bucket if one is available.

        Args:
            key: Client identifier, for example an IP address.

        Returns:
            A pair of (allowed, retry_after_seconds). The delay is 0.0 when allowed, otherwise
            the time until a token is available.
        """
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                bucket = self._buckets[key] = _Bucket(tokens=self.capacity, updated=now)
            elapsed = now - bucket.updated
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self.refill_per_sec)
            bucket.updated = now
            if bucket.tokens >= 1:
                bucket.tokens -= 1
                return True, 0.0
            return False, (1 - bucket.tokens) / self.refill_per_sec
