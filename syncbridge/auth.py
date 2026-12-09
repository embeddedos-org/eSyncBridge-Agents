"""Admin API key auth. Clients send `Authorization: Bearer <key>` or `X-API-Key: <key>`."""
from __future__ import annotations

import hashlib

from fastapi import Header, HTTPException, status

from . import config
from .connectors.base import safe_equals


def key_from_headers(authorization: str | None, x_api_key: str | None) -> str | None:
    if x_api_key:
        return x_api_key
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def key_id(key: str) -> str:
    """Non-secret fingerprint for audit logs."""
    return "key:" + hashlib.sha256(key.encode()).hexdigest()[:10]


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
