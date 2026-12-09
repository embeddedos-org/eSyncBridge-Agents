"""Retry-After header parsing (RFC 9110 section 10.2.3), shared by the chat connectors and the agent tool connectors.

Kept dependency-free so `esyncbridge_agents.connectors.http` can import it without pulling in every chat connector.
"""
from __future__ import annotations

import re
import time
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

# Never trust a server to park a message for longer than this; a bigger value is clamped, not ignored.
MAX_RETRY_AFTER_SECONDS = 900.0

_DELTA_SECONDS = re.compile(r"\d+(\.\d+)?")


def parse_retry_after(value: str | None, now: float | None = None,
                      max_seconds: float = MAX_RETRY_AFTER_SECONDS) -> float | None:
    """Seconds to wait from a Retry-After value, or None when it is missing or unparseable.

    Accepts delta-seconds ("120") and HTTP-dates ("Wed, 21 Oct 2015 07:28:00 GMT"). A date in the past means
    "retry now" (0.0). Results are clamped to `max_seconds`.
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if _DELTA_SECONDS.fullmatch(value):
        seconds = float(value)  # very long digit strings become inf and are clamped below
    else:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if when is None:  # older Pythons return None instead of raising
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = max(0.0, when.timestamp() - (time.time() if now is None else now))
    return min(seconds, max_seconds)


def retry_after_header(resp: Any, now: float | None = None) -> float | None:
    """Parse the Retry-After header of a requests-like response (tolerates objects without `.headers`)."""
    headers = getattr(resp, "headers", None)
    if not headers:
        return None
    value = headers.get("Retry-After")
    if value is None and isinstance(headers, dict):  # plain dicts are case-sensitive
        value = next((v for k, v in headers.items() if str(k).lower() == "retry-after"), None)
    return parse_retry_after(value if isinstance(value, str) else None, now=now)
