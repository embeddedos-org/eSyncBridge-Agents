"""Shared, caching transport for verifying Google-signed tokens (Google Chat, Gmail Pub/Sub pushes).

google-auth's verify functions download Google's public certs on every call. Without a cache, every inbound
request (including unauthenticated junk) would trigger an outbound HTTPS call. Certs rotate slowly, so caching
successful GETs for CERT_TTL seconds is safe.
"""
from __future__ import annotations

import threading
import time

from google.auth import transport
from google.auth.transport import requests as g_requests

CERT_TTL = 3600
CERT_TIMEOUT = 10


class CachingRequest(transport.Request):
    def __init__(self, ttl: int = CERT_TTL):
        self._inner = g_requests.Request()
        self._ttl = ttl
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def __call__(self, url, method="GET", body=None, headers=None, timeout=None, **kwargs):
        cacheable = method == "GET" and body is None
        if cacheable:
            with self._lock:
                hit = self._cache.get(url)
            if hit and hit[0] > time.time():
                return hit[1]
        resp = self._inner(url, method=method, body=body, headers=headers, timeout=timeout or CERT_TIMEOUT, **kwargs)
        if cacheable and resp.status == 200:
            with self._lock:
                self._cache[url] = (time.time() + self._ttl, resp)
        return resp


_shared: CachingRequest | None = None
_shared_lock = threading.Lock()


def request() -> CachingRequest:
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = CachingRequest()
        return _shared
