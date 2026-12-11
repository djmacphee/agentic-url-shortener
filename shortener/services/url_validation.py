"""Target URL validation.

The shortener never fetches targets, so classic server-side request forgery (SSRF) does not
apply directly. But redirecting users to internal addresses, or to non-web schemes such as
javascript:, is an abuse vector. We reject those at creation time.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

ALLOWED_SCHEMES = frozenset({"http", "https"})


class UnsafeURLError(ValueError):
    """The URL is syntactically invalid or points somewhere we refuse to redirect to."""


def validate_target_url(
    url: str, *, max_length: int = 2048, blocked_hosts: frozenset[str] = frozenset()
) -> str:
    """Check that a URL is safe to redirect to and return it trimmed.

    Only http(s) URLs with a host are accepted. URLs with embedded credentials, blocked or
    internal hostnames, and non-public IP literals are rejected. No network request is made.

    Args:
        url: The candidate target URL. Surrounding whitespace is stripped.
        max_length: Longest accepted URL, in characters.
        blocked_hosts: Hostnames that are always refused.

    Returns:
        The validated URL with surrounding whitespace removed.

    Raises:
        UnsafeURLError: The URL is empty, too long, malformed, not http(s), has no host,
            carries credentials, or points at a blocked or non-public address.
    """
    url = url.strip()
    if not url or len(url) > max_length:
        raise UnsafeURLError("URL is empty or too long")
    if any(ch.isspace() or ord(ch) < 0x20 for ch in url):
        raise UnsafeURLError("URL contains whitespace or control characters")

    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeURLError("only http and https URLs are allowed")
    host = (parts.hostname or "").lower()
    if not host:
        raise UnsafeURLError("URL has no host")
    if parts.username or parts.password:
        raise UnsafeURLError("credentials in URLs are not allowed")
    if host in blocked_hosts or host.endswith(".localhost") or host.endswith(".internal"):
        raise UnsafeURLError("target host is not allowed")

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return url  # a hostname, not an IP literal
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
        raise UnsafeURLError("target address is not publicly routable")
    return url
