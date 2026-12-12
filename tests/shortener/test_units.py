"""Unit tests for pure components."""

from __future__ import annotations

import pytest

from shortener.middleware.rate_limit import TokenBucketLimiter
from shortener.services.codes import ALPHABET, generate_code, is_reserved
from shortener.services.url_validation import UnsafeURLError, validate_target_url


def test_generate_code_alphabet_and_length() -> None:
    """Generated codes have the requested length, use base62 and do not repeat."""
    code = generate_code(9)
    assert len(code) == 9
    assert set(code) <= set(ALPHABET)
    assert len({generate_code() for _ in range(500)}) == 500  # random, not sequential


def test_generate_code_rejects_short_lengths() -> None:
    """Code lengths below 4 raise ValueError."""
    with pytest.raises(ValueError):
        generate_code(3)


def test_reserved_codes_case_insensitive() -> None:
    """Reserved codes are matched regardless of case, and ordinary codes are not reserved."""
    assert is_reserved("Links")
    assert not is_reserved("abc123")


@pytest.mark.parametrize("url", ["https://example.com", "http://example.com/a?b=c#d",
                                 "https://8.8.8.8/x"])
def test_valid_urls(url: str) -> None:
    """Well-formed public http(s) URLs are accepted unchanged."""
    assert validate_target_url(url) == url


@pytest.mark.parametrize("url", ["", "example.com", "data:text/html,hi", "http://192.168.1.1",
                                 "http://[::1]/", "http://169.254.169.254/latest",
                                 "http://0.0.0.0/", "http://[::]/", "http://100.64.0.1/",
                                 "http://224.0.0.1/", "http://[::ffff:127.0.0.1]/",
                                 "http://a.internal/", "https://exa mple.com",
                                 "http://x" + "a" * 3000])
def test_invalid_urls(url: str) -> None:
    """Empty, non-http, private, internal, spaced and over-long URLs raise UnsafeURLError."""
    with pytest.raises(UnsafeURLError):
        validate_target_url(url)


def test_token_bucket_refills_over_time() -> None:
    """A token bucket empties, reports the wait, refills with time and is per client."""
    now = [0.0]
    limiter = TokenBucketLimiter(per_minute=60, clock=lambda: now[0])
    for _ in range(60):
        assert limiter.acquire("ip")[0]
    allowed, retry = limiter.acquire("ip")
    assert not allowed and retry == pytest.approx(1.0)
    now[0] += 1.0
    assert limiter.acquire("ip")[0]
    assert limiter.acquire("other-ip")[0]  # buckets are per client


def test_token_bucket_evicts_idle_and_lru_buckets_at_cap() -> None:
    """Bucket storage stays bounded by max_buckets, evicting idle clients first."""
    now = [0.0]
    limiter = TokenBucketLimiter(per_minute=60, clock=lambda: now[0], max_buckets=3)
    for key in ("a", "b", "c"):
        assert limiter.acquire(key)[0]
    now[0] += 61.0  # all previous buckets are now fully refilled (idle)
    assert limiter.acquire("d")[0]
    assert list(limiter._buckets) == ["d"]

    for i in range(10):
        assert limiter.acquire(f"ip-{i}")[0]
    assert len(limiter._buckets) <= 3


def test_generate_candidates_skips_reserved_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Random code generation skips reserved path names even at short lengths."""
    from shortener.services import links

    seq = iter(["docs", "healthz", "ab12", "cd34", "ef56", "gh78", "ij90"])
    monkeypatch.setattr(links, "generate_code", lambda length: next(seq))
    cands = links._generate_candidates(4)
    assert "docs" not in cands and "healthz" not in cands
    assert cands == ["ab12", "cd34", "ef56", "gh78", "ij90"]
