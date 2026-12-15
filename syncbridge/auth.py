"""Admin API key auth. Clients send `Authorization: Bearer <key>` or `X-API-Key: <key>`."""
from __future__ import annotations

import hashlib
from functools import lru_cache

from fastapi import Header, HTTPException, status

from . import config
from .connectors.base import safe_equals


def key_from_headers(authorization: str | None, x_api_key: str | None) -> str | None:
    if x_api_key:
        return x_api_key
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


@lru_cache(maxsize=128)
def key_id(key: str) -> str:
    """Non-secret, stable fingerprint of a key for audit logs and rate-limit buckets.

    Uses PBKDF2 (a deliberately slow, salted hash) rather than a bare SHA-256, so the short fingerprint that
    appears in logs gives no fast way to test guesses of a key. Only call this for keys that have already been
    validated: the cache (bounded, keyed by configured keys) makes the cost a one-time ~0.1 s per key and process,
    and unknown keys sent by clients are never hashed, so they cannot be used to burn CPU.
    """
    digest = hashlib.pbkdf2_hmac("sha256", key.encode("utf-8", "surrogateescape"), b"esyncbridge-key-id", 100_000)
    return "key:" + digest.hex()[:10]


def require_api_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> str:
    keys = config.api_keys()
    if not keys:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "No admin API keys configured (SYNCBRIDGE_API_KEYS)")
    key = key_from_headers(authorization, x_api_key)
    if not key or not any(safe_equals(key, k) for k in keys):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key")
    return key_id(key)
