"""API key auth for the gateway and the MCP endpoint.

Clients send either `Authorization: Bearer <key>` or `X-API-Key: <key>`.
Keys come from AGENT_API_KEYS (comma-separated; legacy EOS_API_KEYS also works) so each team or integration can get its own key.
"""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, status

from .. import config


def _equals(a: str, b: str) -> bool:
    """Constant-time comparison on bytes: str compare_digest raises TypeError on non-ASCII header values (-> 500)."""
    return hmac.compare_digest(a.encode("utf-8", "surrogateescape"), b.encode("utf-8", "surrogateescape"))


def key_from_headers(authorization: str | None, x_api_key: str | None) -> str | None:
    if x_api_key:
        return x_api_key
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def is_valid_key(key: str | None) -> bool:
    if not key:
        return False
    return any(_equals(key, valid) for valid in config.api_keys())


def require_api_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> str:
    if not config.api_keys():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Gateway has no API keys configured (AGENT_API_KEYS)")
    key = key_from_headers(authorization, x_api_key)
    if not key or not is_valid_key(key):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key")
    return key


def require_shared_secret(env_name: str, provided: str | None) -> None:
    """For platform webhooks (Jira, Salesforce) that send a fixed secret header."""
    expected = config.env(env_name)
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"{env_name} is not configured")
    if not provided or not _equals(provided, expected):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid webhook secret")


class ApiKeyASGIMiddleware:
    """Protects a mounted ASGI app (the MCP server) with the same API keys."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
            key = key_from_headers(headers.get("authorization"), headers.get("x-api-key"))
            if not config.api_keys() or not is_valid_key(key):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": b'{"detail":"Invalid or missing API key"}'})
                return
        await self.app(scope, receive, send)
