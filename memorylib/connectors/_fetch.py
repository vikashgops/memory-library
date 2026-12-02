"""Bounded fetching shared by the public-feed connectors.

Connector boundary: these connectors exist to read specific public,
unauthenticated feeds. They are not a general HTTP client. Every fetch
is https-only, restricted to an explicit host allowlist (checked again
after redirects, so a redirect cannot smuggle the request to a private
or localhost address), body-capped and time-boxed.
"""
from __future__ import annotations

import json
import urllib.request
from urllib.parse import urlparse

MAX_BODY_BYTES = 10 * 1024 * 1024  # 10 MB - far above any feed we read


def _check_url(url: str, allowed_hosts: tuple[str, ...]) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"refusing non-https URL {url!r}")
    host = parsed.hostname or ""
    if not any(host == h or host.endswith("." + h) for h in allowed_hosts):
        raise ValueError(
            f"refusing unexpected host {host!r}; "
            f"allowed: {', '.join(allowed_hosts)}")


def fetch_json(url: str, allowed_hosts: tuple[str, ...],
               timeout: int = 30) -> dict:
    """GET a JSON document inside the connector boundary."""
    _check_url(url, allowed_hosts)
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        _check_url(resp.geturl(), allowed_hosts)  # post-redirect target
        body = resp.read(MAX_BODY_BYTES + 1)
    if len(body) > MAX_BODY_BYTES:
        raise ValueError(
            f"response larger than {MAX_BODY_BYTES} bytes; refusing")
    return json.loads(body)
