"""Small shared HTTP helper so every connector gets timeouts and readable errors."""
from __future__ import annotations

import math
import time
from typing import Any

import requests

from syncbridge.retry_after import retry_after_header

TIMEOUT = 20
# A 429/503 whose Retry-After is at most this many seconds is retried once after waiting; anything longer (or a
# second throttle) is reported to the caller with the wait, rather than blocking the agent's tool call.
RETRY_AFTER_BUDGET_SECONDS = 3.0
_THROTTLED = (429, 503)
_sleep = time.sleep  # patched in tests


class ConnectorError(RuntimeError):
    pass


def _send(method: str, url: str, kwargs: dict[str, Any]) -> requests.Response:
    try:
        return requests.request(method, url, **kwargs)  # noqa: S113 - timeout set via setdefault in request()
    except requests.RequestException as e:  # incl. read timeouts: never retried, the call may have taken effect
        raise ConnectorError(f"{method} {url} failed: {e}") from e


def _wait_hint(resp: requests.Response) -> float | None:
    return retry_after_header(resp) if resp.status_code in _THROTTLED else None


def request(method: str, url: str, **kwargs: Any) -> Any:
    kwargs.setdefault("timeout", TIMEOUT)
    resp = _send(method, url, kwargs)
    wait = _wait_hint(resp)
    if wait is not None and wait <= RETRY_AFTER_BUDGET_SECONDS:
        # 429/503 mean the server did not act on the request, so one retry is safe even for writes.
        _sleep(wait)
        resp = _send(method, url, kwargs)
        wait = _wait_hint(resp)
    if resp.status_code >= 400:
        message = f"{method} {url} -> HTTP {resp.status_code}: {resp.text[:300]}"
        if wait is not None:
            message += f" (rate limited or unavailable; retry after {math.ceil(wait)}s)"
        elif resp.status_code in _THROTTLED:
            message += " (rate limited or unavailable; retry later)"
        raise ConnectorError(message)
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return resp.text
