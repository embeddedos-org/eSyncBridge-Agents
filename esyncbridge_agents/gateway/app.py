"""eSyncBridge-Agents API gateway.

One HTTPS service that fronts everything:
  GET  /healthz                    liveness (no auth)
  GET  /v1/connectors              which third-party systems are connected      (API key)
  GET  /v1/tools                   tools the agent can use                      (API key)
  POST /v1/tools/{name}            call one tool directly                       (API key)
  POST /v1/chat                    ask the agent (it may use tools)             (API key)
  POST /webhooks/google-chat       Google Chat app endpoint                     (Google-signed JWT)
  POST /webhooks/jira              Jira Automation / webhook                    (shared secret)
  POST /webhooks/salesforce        Salesforce Flow / Apex callout               (shared secret)
  *    /mcp                        MCP server, Streamable HTTP                  (API key)
  *    /sync/...                   SyncBridge message sync, if SYNCBRIDGE_ENABLED (see syncbridge/app.py)

Run locally:  uvicorn esyncbridge_agents.gateway.app:app --reload
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .. import __version__, ai, config, tools
from ..adapters import google_chat, jira_webhook, salesforce_webhook
from ..mcp_server import build_server, http_app
from .auth import ApiKeyASGIMiddleware, require_api_key

logging.basicConfig(level=config.env("LOG_LEVEL", "INFO"))
log = logging.getLogger("esyncbridge_agents.gateway")


class Message(BaseModel):
    role: Literal["user", "assistant", "model"]
    content: str


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1)
    use_tools: bool = True
    system_prompt: str | None = None


class ChatResponse(BaseModel):
    reply: str | None
    model: str


def create_app() -> FastAPI:
    """Build a gateway app. Each app gets its own MCP server (its session manager can only start once)."""
    tools.load_all()
    mcp = build_server()

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="eSyncBridge-Agents Gateway", version=__version__, lifespan=lifespan)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": __version__}

    @app.get("/v1/connectors", dependencies=[Depends(require_api_key)])
    def list_connectors() -> list[dict]:
        return [
            {"name": c.name, "description": c.description, "configured": c.is_configured(),
             "required_env": list(c.required_env)}
            for c in tools.connectors()
        ]

    @app.get("/v1/tools", dependencies=[Depends(require_api_key)])
    def list_tools() -> list[dict]:
        return [
            {"name": t.name, "connector": t.connector, "writes": t.writes, "description": t.description,
             "parameters": t.parameters()}
            for t in tools.available()
        ]

    @app.post("/v1/tools/{name}", dependencies=[Depends(require_api_key)])
    def call_tool(name: str, arguments: dict[str, Any] | None = None) -> dict:
        if tools.get(name) is None:
            raise HTTPException(404, f"Tool '{name}' is not available")
        try:
            return {"result": tools.call(name, arguments or {})}
        except TypeError as e:
            raise HTTPException(422, f"Bad arguments: {e}") from e
        except Exception as e:  # connector errors -> 502, never leak a stack trace
            log.exception("Tool %s failed", name)
            raise HTTPException(502, f"Tool '{name}' failed: {e}") from e

    @app.post("/v1/chat", response_model=ChatResponse, dependencies=[Depends(require_api_key)])
    def chat(req: ChatRequest) -> ChatResponse:
        turns = [("model" if m.role != "user" else "user", m.content) for m in req.messages]
        try:
            reply = ai.ask(turns, system_prompt=req.system_prompt, use_tools=req.use_tools)
        except Exception as e:
            log.exception("Chat failed")
            raise HTTPException(502, f"AI call failed: {e}") from e
        return ChatResponse(reply=reply, model=ai.model_name())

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
