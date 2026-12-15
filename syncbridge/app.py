"""SyncBridge HTTP service.

  GET    /healthz                    liveness (public)
  POST   /webhooks/{platform}        platform events (each connector verifies its own signature/token)
  GET    /v1/connectors              connector status                         (admin API key)
  GET    /v1/bridges                 list bridges                             (admin API key)
  POST   /v1/bridges                 create a bridge                          (admin API key)
  GET    /v1/bridges/{id}            one bridge                               (admin API key)
  PATCH  /v1/bridges/{id}            enable / disable                         (admin API key)
  DELETE /v1/bridges/{id}            delete                                   (admin API key)
  GET    /v1/activity                recent deliveries (metadata only)        (admin API key)
  GET    /v1/audit                   admin + agent audit log                  (admin API key)

Mounted by the eSyncBridge-Agents gateway at /sync when SYNCBRIDGE_ENABLED=true (all paths above get the /sync prefix).
Standalone:  uvicorn syncbridge.app:app --reload
"""
from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import __version__, config
from .agents import AgentBridge
from .auth import require_api_key
from .connectors import default_connectors
from .connectors.base import Connector, Loader, VerificationError, WebhookRequest
from .engine import SyncEngine
from .logsafe import log_safe
from .models import Platform
from .store import Store

logging.basicConfig(level=config.env("LOG_LEVEL", "INFO"))
log = logging.getLogger("syncbridge")

MAX_WEBHOOK_BYTES = 1_000_000


class Endpoint(BaseModel):
    platform: Platform
    channel_id: str = Field(min_length=1, max_length=512)
    direction: Literal["both", "send", "receive"] = "both"


class BridgeIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    endpoints: list[Endpoint] = Field(min_length=2, max_length=20)


class BridgePatch(BaseModel):
    enabled: bool


async def read_limited_body(request: Request) -> bytes:
    """Read the request body, refusing anything over MAX_WEBHOOK_BYTES without buffering it all first."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "Payload too large")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_WEBHOOK_BYTES:
            raise HTTPException(413, "Payload too large")
        chunks.append(chunk)
    return b"".join(chunks)


def create_app(store: Store | None = None, connectors: dict[Platform, Connector] | None = None,
               agent: AgentBridge | None = None, engine: SyncEngine | None = None) -> FastAPI:
    store = store or Store(config.database_path())
    connectors = connectors if connectors is not None else default_connectors()
    agent = agent if agent is not None else AgentBridge.from_env()
    engine = engine or SyncEngine(store, connectors, agent)
    engine.register_followups()  # post node results that finished elsewhere or before a restart
    seed = config.env_json("SYNCBRIDGE_BRIDGES_JSON")
    if seed:
        try:
            created = store.seed_bridges(seed)
            for bridge_id in created:
                store.audit("config", "bridge.seed", f"id={bridge_id}")
        except (KeyError, TypeError, ValueError, sqlite3.IntegrityError) as e:
            log.error("SYNCBRIDGE_BRIDGES_JSON is invalid, no bridges seeded: %s", e)
    store.maybe_purge(config.retention_days(), force=True)

    stop = threading.Event()

    def retry_worker() -> None:
        while not stop.wait(30):
            try:
                engine.process_retries()
            except Exception:
                log.exception("Retry queue processing failed")

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        if engine.retry_queue:
            threading.Thread(target=retry_worker, name="syncbridge-retry", daemon=True).start()
        try:
            yield
        finally:
            stop.set()

    app = FastAPI(title="SyncBridge", version=__version__, lifespan=lifespan)
    app.state.store, app.state.engine = store, engine

    def process(loaders: list[Loader]) -> None:
        for load in loaders:
            try:
                loaded = load()
            except Exception:
                log.exception("Failed to load inbound event")
                continue
            for msg in (loaded if isinstance(loaded, list) else [loaded]):
                if msg is None:
                    continue
                try:  # one bad message must not stop the others in the same batch
                    engine.handle(msg)
                except Exception:
                    log.exception("Failed to process inbound message %s:%s", msg.platform, msg.message_id)
        store.maybe_purge(config.retention_days())

    @app.get("/healthz")
    def healthz() -> dict:
        return {"ok": True, "version": __version__}

    @app.post("/webhooks/{platform}")
    async def webhook(platform: str, request: Request, background: BackgroundTasks) -> Response:
        try:
            conn = connectors[Platform(platform)]
        except (ValueError, KeyError) as e:
            raise HTTPException(404, "Unknown platform") from e
        if not conn.can_receive or not conn.is_configured():
            raise HTTPException(503, f"{platform} connector is not configured")
        body = await read_limited_body(request)
        req = WebhookRequest(headers={k.lower(): v for k, v in request.headers.items()},
                             query=dict(request.query_params), body=body)
        try:
            # Verification may do blocking I/O (e.g. fetching Google certs): keep it off the event loop.
            result = await run_in_threadpool(conn.handle_webhook, req)
        except VerificationError as e:
            log.warning("Rejected %s webhook: %s", log_safe(platform), log_safe(e))
            raise HTTPException(401, "Verification failed") from e
        except (ValueError, TypeError, AttributeError, KeyError) as e:  # includes JSON/Unicode decode errors
            log.warning("Malformed %s webhook: %s: %s", log_safe(platform), type(e).__name__, log_safe(e))
            raise HTTPException(400, "Malformed payload") from e
        if result.loaders:
            background.add_task(process, result.loaders)
        if result.media_type == "text/plain":
            return PlainTextResponse(str(result.body or ""), status_code=result.status)
        return JSONResponse(result.body if result.body is not None else {}, status_code=result.status)

    @app.get("/v1/connectors")
    def list_connectors(_: str = Depends(require_api_key)) -> list[dict]:
        return [{"platform": str(p), "configured": c.is_configured(), "can_receive": c.can_receive,
                 "can_send": c.can_send, "required_env": list(c.required_env)} for p, c in connectors.items()]

    @app.get("/v1/bridges")
    def list_bridges(_: str = Depends(require_api_key)) -> list[dict]:
        return store.list_bridges()

    @app.post("/v1/bridges", status_code=201)
    def create_bridge(body: BridgeIn, actor: str = Depends(require_api_key)) -> dict:
        try:
            endpoints = [(e.platform, e.channel_id, e.direction) for e in body.endpoints]
            bridge_id = store.create_bridge(body.name, endpoints)
        except (ValueError, sqlite3.IntegrityError) as e:
            raise HTTPException(422, str(e)) from e
        store.audit(actor, "bridge.create", f"id={bridge_id} name={body.name}")
        return store.get_bridge(bridge_id) or {}

    @app.get("/v1/bridges/{bridge_id}")
    def get_bridge(bridge_id: int, _: str = Depends(require_api_key)) -> dict:
        bridge = store.get_bridge(bridge_id)
        if bridge is None:
            raise HTTPException(404, "Bridge not found")
        return bridge

    @app.patch("/v1/bridges/{bridge_id}")
    def patch_bridge(bridge_id: int, body: BridgePatch, actor: str = Depends(require_api_key)) -> dict:
        if not store.set_enabled(bridge_id, body.enabled):
            raise HTTPException(404, "Bridge not found")
        store.audit(actor, "bridge.enable" if body.enabled else "bridge.disable", f"id={bridge_id}")
        return store.get_bridge(bridge_id) or {}

    @app.delete("/v1/bridges/{bridge_id}", status_code=204)
    def delete_bridge(bridge_id: int, actor: str = Depends(require_api_key)) -> Response:
        if not store.delete_bridge(bridge_id):
            raise HTTPException(404, "Bridge not found")
        store.audit(actor, "bridge.delete", f"id={bridge_id}")
        return Response(status_code=204)

    @app.get("/v1/activity")
    def activity(limit: int = 100, _: str = Depends(require_api_key)) -> list[dict]:
        return store.deliveries(max(1, min(limit, 1000)))

    @app.get("/v1/retry-queue")
    def retry_queue(_: str = Depends(require_api_key)) -> dict:
        return {"enabled": engine.retry_queue, "pending": store.retry_count()}

    @app.get("/v1/audit")
    def audit(limit: int = 100, _: str = Depends(require_api_key)) -> list[dict]:
        return store.audit_log(max(1, min(limit, 1000)))

    return app


def __getattr__(name: str):
    # Lazy module-level `app` so importing syncbridge.app in tests does not open the default database.
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
