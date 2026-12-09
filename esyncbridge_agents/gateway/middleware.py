"""Gateway ASGI middleware: per-caller rate limits and HTTP metrics for every route, including /sync and /mcp.

Route classes (see ratelimit.py for the env settings):
  exempt   GET/HEAD /healthz and /sync/healthz only
  ai       POST /v1/chat, POST /v1/tools/{name}, POST /v1/nodes/{name}/tasks, and MCP "tools/call" requests to
           POST /mcp (each one runs a model, a tool or a coding agent)
  webhook  /webhooks/<name>, /sync/webhooks/<platform>: keyed by client IP *and* endpoint, generous default, so
           junk sent to one endpoint cannot starve another platform's events, and platform retries are not dropped
           (SyncBridge drops duplicate message ids, so a retried event is still processed once)
  default  everything else, including /metrics (so a weak METRICS_TOKEN cannot be brute-forced at full speed)

A request with more than one Authorization or X-API-Key header is refused (400): the limiter and the route's auth
must never disagree about which key a request carries.

Callers with a valid gateway key (full or scoped) are keyed by the key's fingerprint (Principal.key_id), never the
key itself. Everyone else is keyed by client IP. The IP is uvicorn's view of the client: with --proxy-headers it
takes X-Forwarded-For only from FORWARDED_ALLOW_IPS (default 127.0.0.1); this middleware never reads that header
itself, so a client cannot pick its own bucket.

Metrics use the route template ("/v1/tools/{name}"), never the raw path, so label sets stay bounded.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from typing import Any

from starlette.routing import BaseRoute, Match, Mount, get_route_path

from .. import metrics
from ..ratelimit import AI, DEFAULT, WEBHOOK, RateLimits, retry_after
from .auth import key_from_headers, principal_for

UNMATCHED = "unmatched"
EXEMPT = frozenset({"/healthz", "/sync/healthz"})
EXEMPT_METHODS = frozenset({"GET", "HEAD"})
MCP_PATHS = frozenset({"/mcp", "/mcp/"})
MCP_BODY_LIMIT = 1_000_000  # bytes inspected to find a JSON-RPC "tools/call"; larger bodies count as AI calls
AUTH_HEADERS = (b"authorization", b"x-api-key")
METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
# Matched against the request path itself (not the router's internals), so the budget a request uses cannot change
# silently with a framework upgrade. Same decoded path and the same "no slash in a parameter" rule as the router.
AI_PATHS = re.compile(r"^/v1/chat$|^/v1/tools/[^/]+$|^/v1/nodes/[^/]+/tasks$")

REQUESTS = ("http_requests_total", "HTTP requests by method, route template and status code.")
DURATION = ("http_request_duration_seconds", "HTTP request duration in seconds by method and route template.")
LIMITED = ("rate_limited_total", "Requests refused with 429 by the gateway rate limiter, by route template.")


def _routes_of(app: Any) -> list[BaseRoute]:
    """Routes of a mounted app, looking through simple wrappers such as ApiKeyASGIMiddleware."""
    for _ in range(4):
        routes = getattr(app, "routes", None)
        if routes:
            return list(routes)
        app = getattr(app, "app", None)
        if app is None:
            break
    return []


def route_template(routes: Iterable[BaseRoute], scope: dict) -> str:
    """The path template the router will pick for this request ("unmatched" if none). Does not modify scope."""
    partial: str | None = None
    for route in routes:
        match, child = route.matches(scope)
        if match == Match.NONE:
            continue
        if isinstance(route, Mount):
            inner = route_template(route.routes or _routes_of(route.app), {**scope, **child})
            found = UNMATCHED if inner == UNMATCHED else route.path + inner
        elif hasattr(route, "original_router"):  # FastAPI include_router() entry (no prefixes are used here)
            found = route_template(route.original_router.routes, scope)
        else:
            found = getattr(route, "path", UNMATCHED)
        if match == Match.FULL:
            return found
        partial = partial or found  # e.g. wrong method: the router answers 405 for this route
    return partial or UNMATCHED


def route_class(method: str, path: str) -> str | None:
    """Which rate-limit budget a request for this path uses; None = exempt. MCP bodies are refined in the middleware."""
    if path in EXEMPT and method in EXEMPT_METHODS:
        return None
    if path.startswith(("/webhooks/", "/sync/webhooks/")):
        return WEBHOOK
    if method == "POST" and AI_PATHS.match(path):
        return AI
    return DEFAULT


def client_ip(scope: dict) -> str:
    client = scope.get("client")
    return f"ip:{client[0]}" if client else "ip:unknown"


def header_values(scope: dict, name: bytes) -> list[str]:
    return [v.decode("latin-1") for k, v in scope.get("headers", []) if k.lower() == name]


def duplicate_auth(scope: dict) -> bool:
    return any(len(header_values(scope, name)) > 1 for name in AUTH_HEADERS)


def webhook_endpoint(path: str) -> str:
    """/webhooks/<name> or /sync/webhooks/<platform>; deeper segments don't create new buckets."""
    parts = path.split("/")
    return "/".join(parts[:4] if path.startswith("/sync/") else parts[:3])


def identity(scope: dict, klass: str, path: str = "") -> str:
    if klass == WEBHOOK:
        return f"{client_ip(scope)}|{webhook_endpoint(path)}"
    auth, api_key = (next(iter(header_values(scope, name)), None) for name in AUTH_HEADERS)
    principal = principal_for(key_from_headers(auth, api_key))
    return principal.key_id if principal is not None else client_ip(scope)


def calls_a_tool(body: bytes) -> bool:
    """True if a JSON-RPC message (or batch) asks the MCP server to call a tool. Unparseable = treat as a call."""
    try:
        parsed = json.loads(body)
    except ValueError:
        return True
    messages = parsed if isinstance(parsed, list) else [parsed]
    return any(isinstance(m, dict) and m.get("method") == "tools/call" for m in messages)


async def buffer_body(receive: Any, limit: int) -> tuple[list[dict], bytes, bool]:
    """Read request body messages up to `limit` bytes; returns (messages to replay, body so far, complete)."""
    messages, body = [], b""
    while True:
        message = await receive()
        messages.append(message)
        if message["type"] != "http.request":
            return messages, body, False  # e.g. http.disconnect
        body += message.get("body", b"")
        if not message.get("more_body", False):
            return messages, body, True
        if len(body) > limit:
            return messages, body, False


def replaying(messages: list[dict], receive: Any) -> Any:
    pending = list(messages)

    async def replay() -> dict:
        return pending.pop(0) if pending else await receive()

    return replay


class GatewayMiddleware:
    def __init__(self, app: Any, gateway: Any, limits: RateLimits):
        self.app = app
        self.gateway = gateway  # the FastAPI app whose routes (and mounts) decide the template
        self.limits = limits

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        method = scope.get("method", "GET")
        method = method if method in METHODS else "OTHER"  # a client can send any method name
        template = route_template(self.gateway.routes, scope)
        path = get_route_path(scope)
        klass = route_class(method, path)
        status = 500  # if the app raises before responding, ServerErrorMiddleware answers 500
        finished: float | None = None
        try:
            if duplicate_auth(scope):
                status = 400
                await self._reply(send, 400, {"detail": "Send a single Authorization or X-API-Key header"})
                return
            if klass == DEFAULT and method == "POST" and path in MCP_PATHS:
                messages, body, complete = await buffer_body(receive, MCP_BODY_LIMIT)
                receive = replaying(messages, receive)
                if not complete or calls_a_tool(body):
                    klass = AI  # an MCP tool call runs a model or a connector, like POST /v1/tools/{name}
            if klass is not None:
                wait = self.limits.check(klass, identity(scope, klass, path))
                if wait > 0:
                    status = 429
                    metrics.inc(*LIMITED, route=template)
                    await self._too_many(send, retry_after(wait))
                    return

            async def send_status(message: dict) -> None:
                nonlocal status, finished
                if message["type"] == "http.response.start":
                    status = message["status"]
                elif message["type"] == "http.response.body" and not message.get("more_body", False):
                    finished = time.perf_counter()  # background tasks run after this; they aren't request latency
                await send(message)

            await self.app(scope, receive, send_status)
        finally:
            end = finished or time.perf_counter()
            metrics.inc(*REQUESTS, method=method, route=template, status=str(status))
            metrics.observe(*DURATION, end - started, method=method, route=template)

    @staticmethod
    async def _reply(send: Any, status: int, payload: dict, headers: list[tuple[bytes, bytes]] | None = None) -> None:
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                *(headers or [])]})
        await send({"type": "http.response.body", "body": body})

    @classmethod
    async def _too_many(cls, send: Any, seconds: int) -> None:
        await cls._reply(send, 429, {"detail": f"Rate limit exceeded. Retry in {seconds} seconds."},
                         [(b"retry-after", str(seconds).encode())])

