"""API key auth for the gateway and the MCP endpoint.

Clients send either `Authorization: Bearer <key>` or `X-API-Key: <key>`.

Two kinds of keys:
  * AGENT_API_KEYS (comma-separated; legacy EOS_API_KEYS also works): full access to every /v1 route and /mcp.
  * AGENT_SCOPED_KEYS (JSON): {"<key>": {"agents": ["hr", "support"], "nodes": ["build-box"]}}. A scoped key may
    only chat with the listed agents, list/call only the tools those agents may use, and submit tasks only to the
    listed nodes. It cannot use admin routes or /mcp (one MCP endpoint cannot filter tools per caller).
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from syncbridge.auth import key_id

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


def bearer_matches(authorization: str | None, expected: str) -> bool:
    """`Authorization: Bearer <expected>`, compared in constant time."""
    provided = key_from_headers(authorization, None)
    return bool(provided and expected) and _equals(provided or "", expected)


def is_valid_key(key: str | None) -> bool:
    if not key:
        return False
    return any(_equals(key, valid) for valid in config.api_keys())


@dataclass(frozen=True)
class Principal:
    key_id: str
    full: bool
    agents: frozenset[str] = field(default_factory=frozenset)
    nodes: frozenset[str] = field(default_factory=frozenset)

    def may_use_agent(self, name: str) -> bool:
        return self.full or name in self.agents

    def may_use_node(self, name: str) -> bool:
        return self.full or name in self.nodes


def scoped_keys() -> dict[str, dict]:
    raw = config.env_json("AGENT_SCOPED_KEYS", {})
    return raw if isinstance(raw, dict) else {}


def _names(value: object) -> frozenset[str]:
    """A scope list. Anything but a list grants nothing (a bare string must not become a set of letters)."""
    return frozenset(str(v) for v in value) if isinstance(value, list) else frozenset()


def principal_for(key: str | None) -> Principal | None:
    if not key:
        return None
    # The fingerprint is computed only after the key matched, so unknown keys are never hashed (see key_id).
    if is_valid_key(key):
        return Principal(key_id(key), True)
    for candidate, scope in scoped_keys().items():
        if _equals(key, str(candidate)) and isinstance(scope, dict):
            return Principal(key_id(key), False, _names(scope.get("agents")), _names(scope.get("nodes")))
    return None


def require_principal(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> Principal:
    """Any valid key: full or scoped."""
    if not config.api_keys() and not scoped_keys():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Gateway has no API keys configured (AGENT_API_KEYS)")
    principal = principal_for(key_from_headers(authorization, x_api_key))
    if principal is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key")
    return principal


Caller = Annotated[Principal, Depends(require_principal)]


def require_api_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
) -> str:
    if not config.api_keys():
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Gateway has no API keys configured (AGENT_API_KEYS)")
    key = key_from_headers(authorization, x_api_key)
    if not key or not is_valid_key(key):
        if principal_for(key) is not None:  # a scoped key on an admin route
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This key is scoped to specific agents")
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
