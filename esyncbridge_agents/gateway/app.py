"""eSyncBridge-Agents API gateway.

One HTTPS service that fronts everything:
  GET  /healthz                    liveness (no auth)
  GET  /metrics                    Prometheus metrics, if METRICS_ENABLED       (METRICS_TOKEN, if set)
  GET  /v1/connectors              which third-party systems are connected      (API key)
  GET  /v1/tools                   tools the agent can use                      (API key or scoped key)
  GET  /v1/agents                  named agents (AGENTS_JSON)                   (API key or scoped key)
  GET  /v1/mcp-servers             external MCP servers and their tools          (API key)
  POST /v1/tools/{name}            call one tool directly                       (API key or scoped key)
  POST /v1/chat                    ask the agent (it may use tools)             (API key or scoped key)
  POST /webhooks/google-chat       Google Chat app endpoint                     (Google-signed JWT)
  POST /webhooks/jira              Jira Automation / webhook                    (shared secret)
  POST /webhooks/salesforce        Salesforce Flow / Apex callout               (shared secret)
  *    /v1/node(s)/...             nodes running Claude Code / Codex / Gemini CLI, if NODES_ENABLED (nodes_routes.py)
  *    /mcp                        MCP server, Streamable HTTP                  (API key)
  *    /sync/...                   SyncBridge message sync, if SYNCBRIDGE_ENABLED (see syncbridge/app.py)

Every route except /healthz and /metrics is rate limited per API key (or per client IP without one); see
ratelimit.py and gateway/middleware.py.

Run locally:  uvicorn esyncbridge_agents.gateway.app:app --reload
"""
from __future__ import annotations

import contextlib
import logging
import platform
import threading
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from syncbridge.logsafe import log_safe

from .. import __version__, agents, config, mcp_client, metrics, nodes, providers, tools
from ..adapters import google_chat, jira_webhook, salesforce_webhook
from ..mcp_server import build_server, http_app
from ..ratelimit import RateLimits
from .auth import ApiKeyASGIMiddleware, Caller, Principal, bearer_matches, require_api_key
from .middleware import GatewayMiddleware

logging.basicConfig(level=config.env("LOG_LEVEL", "INFO"))
log = logging.getLogger("esyncbridge_agents.gateway")


AI_REQUESTS = ("ai_requests_total", "AI model calls made through POST /v1/chat, by provider and outcome.")


class Message(BaseModel):
    role: Literal["user", "assistant", "model"]
    content: str


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1)
    use_tools: bool = True
    system_prompt: str | None = None
    agent: str | None = Field(default=None, description="Agent name from GET /v1/agents (default: 'default')")


class ChatResponse(BaseModel):
    reply: str | None
    model: str
    agent: str = "default"


def create_app() -> FastAPI:
    """Build a gateway app. Each app gets its own MCP server (its session manager can only start once)."""
    tools.load_all()
    mcp = build_server()

    stop = threading.Event()

    def refresh_mcp_servers() -> None:
        """Re-check external MCP servers (retries failed ones) so their tools appear without traffic or restarts."""
        interval = max(30, int(config.env("MCP_REFRESH_SECONDS", "300") or 300))
        while not stop.wait(interval):
            try:
                mcp_client.load()
            except Exception:
                log.exception("MCP refresh failed")

    def expire_node_tasks() -> None:
        """Expire node tasks on a timer so chat users hear about tasks no node picked up."""
        while not stop.wait(30):
            try:
                nodes.registry().expire()
            except Exception:
                log.exception("Node task expiry failed")

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        if config.env("MCP_SERVERS") or config.env("MCP_SERVERS_FILE"):
            threading.Thread(target=refresh_mcp_servers, name="mcp-refresh", daemon=True).start()
        if nodes.enabled():
            threading.Thread(target=expire_node_tasks, name="node-expiry", daemon=True).start()
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            stop.set()

    app = FastAPI(title="eSyncBridge-Agents Gateway", version=__version__, lifespan=lifespan)
    app.state.rate_limits = RateLimits.from_env()
    app.add_middleware(GatewayMiddleware, gateway=app, limits=app.state.rate_limits)
    metrics.set_gauge("process_start_time_seconds", "Start time of the process since unix epoch in seconds.",
                      metrics.PROCESS_START)
    metrics.set_gauge("esyncbridge_build_info", "Build information; the value is always 1.", 1,
                      version=__version__, python=platform.python_version())

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": __version__}

    @app.get("/metrics", include_in_schema=False)
    def prometheus_metrics(authorization: str | None = Header(default=None)) -> Response:
        if not config.env_bool("METRICS_ENABLED"):  # 404, the same as a route that does not exist
            raise HTTPException(404, "Not Found")
        token = config.env("METRICS_TOKEN")
        if token and not bearer_matches(authorization, token):
            raise HTTPException(401, "Invalid or missing metrics token", headers={"WWW-Authenticate": "Bearer"})
        return Response(metrics.render(), media_type=metrics.CONTENT_TYPE)

    @app.get("/v1/connectors", dependencies=[Depends(require_api_key)])
    def list_connectors() -> list[dict]:
        return [
            {"name": c.name, "description": c.description, "configured": c.is_configured(),
             "required_env": list(c.required_env)}
            for c in tools.connectors()
        ]

    def tool_allowed(who: Principal, name: str) -> bool:
        """Full keys: every tool. Scoped keys: tools any of their agents may use."""
        if who.full:
            return True
        found = agents.all_agents()
        return any(found[a].tools != () and found[a].allows_tool(name) for a in who.agents if a in found)

    @app.get("/v1/tools")
    def list_tools(who: Caller) -> list[dict]:
        return [
            {"name": t.name, "connector": t.connector, "writes": t.writes, "description": t.description,
             "parameters": t.parameters()}
            for t in tools.available() if tool_allowed(who, t.name)
        ]

    @app.post("/v1/tools/{name}")
    def call_tool(name: str, who: Caller, arguments: dict[str, Any] | None = None) -> dict:
        if tools.get(name) is None or not tool_allowed(who, name):  # 404 either way: don't reveal hidden tools
            raise HTTPException(404, f"Tool '{name}' is not available")
        try:
            return {"result": tools.call(name, arguments or {})}
        except TypeError as e:
            raise HTTPException(422, f"Bad arguments: {e}") from e
        except Exception as e:  # connector errors -> 502, never leak a stack trace
            log.exception("Tool %s failed", log_safe(name))
            raise HTTPException(502, f"Tool '{name}' failed: {e}") from e

    @app.get("/v1/agents")
    def list_agents(who: Caller) -> list[dict]:
        return [a.to_dict() for a in agents.all_agents().values() if who.may_use_agent(a.name)]

    @app.get("/v1/mcp-servers", dependencies=[Depends(require_api_key)])
    def list_mcp_servers() -> list[dict]:
        return mcp_client.status()

    @app.post("/v1/chat", response_model=ChatResponse)
    def chat(req: ChatRequest, who: Caller) -> ChatResponse:
        agent = agents.get(req.agent)
        if agent is None or not who.may_use_agent(agent.name):
            raise HTTPException(404, f"Unknown agent '{req.agent}'")
        if req.system_prompt and not who.full:  # a scoped key gets the agent as configured
            raise HTTPException(403, "Scoped keys cannot override the system prompt")
        turns = [("model" if m.role != "user" else "user", m.content) for m in req.messages]
        provider = providers.resolve_name(agent.provider)
        try:
            reply = agents.ask(agent.name, turns, use_tools=req.use_tools, system_prompt=req.system_prompt)
        except Exception as e:
            log.exception("Chat failed")
            metrics.inc(*AI_REQUESTS, provider=provider, outcome="error")
            raise HTTPException(502, f"AI call failed: {e}") from e
        metrics.inc(*AI_REQUESTS, provider=provider, outcome="ok")
        return ChatResponse(reply=reply, model=agent.resolved_model() or "", agent=agent.name)

    if nodes.enabled():
        from .nodes_routes import build_router

        app.include_router(build_router())
    app.include_router(google_chat.router)
    app.include_router(jira_webhook.router)
    app.include_router(salesforce_webhook.router)

    if config.env_bool("SYNCBRIDGE_ENABLED"):
        # Cross-platform message sync (Slack, Teams, Google Chat, Zoom, Webex, Outlook) at /sync.
        from syncbridge.app import create_app as create_sync_app

        app.mount("/sync", create_sync_app())

    # Mounted last so the routes above take priority. MCP lives at /mcp.
    app.mount("/", ApiKeyASGIMiddleware(http_app(mcp)))
    return app


app = create_app()
