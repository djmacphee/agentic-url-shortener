"""Per-client token-bucket rate limiting for write endpoints.

In-memory by design: correct for a single instance. Running several instances needs a shared store
such as Redis. That limitation is documented in docs/ENGINEERING_SUMMARY.md.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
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
    """Thread-safe token-bucket limiter with bounded memory and one bucket per client key.

    Each bucket starts full, holds up to `per_minute` tokens and refills continuously. When the
    bucket table reaches `max_buckets`, fully refilled idle buckets are evicted first and then
    the least-recently-used bucket, keeping memory bounded under rotating-IP floods.

    Args:
        per_minute: Requests allowed per minute; values below 1 are treated as 1.
        clock: Monotonic clock returning seconds. Replaced in tests.
        max_buckets: Upper bound on tracked client keys; values below 1 are treated as 1.

    Attributes:
        capacity: Maximum tokens per bucket.
        refill_per_sec: Tokens added to a bucket each second.
        max_buckets: Upper bound on tracked client keys.
    """

    def __init__(
        self,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        max_buckets: int = 10_000,
    ) -> None:
        self.capacity = float(max(per_minute, 1))
        self.refill_per_sec = self.capacity / 60.0
        self.max_buckets = max(max_buckets, 1)
        self._clock = clock
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()
        self._lock = threading.Lock()

    def _evict_if_full(self, now: float) -> None:
        """Make room for a new bucket when the table is at `max_buckets`.

        Drops buckets that have been idle long enough to be full, then evicts the oldest entry
        if the table is still full. Caller must hold `self._lock`.

        Args:
            now: Current monotonic clock reading.
        """
        if len(self._buckets) < self.max_buckets:
            return
        full_window = self.capacity / self.refill_per_sec
        idle = [k for k, b in self._buckets.items() if now - b.updated >= full_window]
        for k in idle:
            del self._buckets[k]
        while len(self._buckets) >= self.max_buckets:
            self._buckets.popitem(last=False)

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
                self._evict_if_full(now)
                bucket = _Bucket(tokens=self.capacity, updated=now)
                self._buckets[key] = bucket
            else:
                self._buckets.move_to_end(key)
            elapsed = now - bucket.updated
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self.refill_per_sec)
            bucket.updated = now
            if bucket.tokens >= 1:
                bucket.tokens -= 1
                return True, 0.0
            return False, (1 - bucket.tokens) / self.refill_per_sec
