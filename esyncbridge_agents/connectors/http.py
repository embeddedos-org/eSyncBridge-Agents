"""Small shared HTTP helper so every connector gets timeouts and readable errors."""
from __future__ import annotations

from typing import Any

import requests

TIMEOUT = 20


class ConnectorError(RuntimeError):
    pass


def request(method: str, url: str, **kwargs: Any) -> Any:
    kwargs.setdefault("timeout", TIMEOUT)
    try:
        resp = requests.request(method, url, **kwargs)  # noqa: S113 - timeout set via setdefault above
    except requests.RequestException as e:
        raise ConnectorError(f"{method} {url} failed: {e}") from e
    if resp.status_code >= 400:
        raise ConnectorError(f"{method} {url} -> HTTP {resp.status_code}: {resp.text[:300]}")
    if not resp.content:
        return None
    try:
        return resp.json()
    except ValueError:
        return resp.text
