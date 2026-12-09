"""HTTP routes for nodes (see esyncbridge_agents/nodes.py). Mounted only when NODES_ENABLED=true.

Node-facing (the node's own credentials):
  POST /v1/node/register              Bearer <pre-auth key from NODE_AUTH_KEYS>  -> {"name", "token", "status"}
  GET  /v1/node/poll?wait=25          Bearer <node token>  -> 200 task | 204 nothing to do
  POST /v1/node/tasks/{id}/result     Bearer <node token>  {"ok", "output", "exit_code"}

People and services (gateway API keys):
  GET    /v1/nodes                    full key: every node; scoped key: its nodes
  POST   /v1/nodes/{name}/tasks       {"prompt", "runner"?, "wait"?}  (full key, or a scoped key listing the node)
  GET    /v1/nodes/tasks/{id}?wait=N  same permission as submitting to that node
  POST   /v1/nodes/{name}/approve     full key only
  POST   /v1/nodes/{name}/revoke      full key only
  DELETE /v1/nodes/{name}             full key only
"""
from __future__ import annotations

import asyncio
import math
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from .. import nodes
from .auth import Caller, key_from_headers, require_api_key

MAX_WAIT = 50.0


class RegisterRequest(BaseModel):
    name: str
    runners: list[str]
    hostname: str | None = None


class ResultRequest(BaseModel):
    ok: bool
    output: str = ""
    exit_code: int | None = Field(default=None, ge=-(2**31), le=2**32)


class TaskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=nodes.MAX_PROMPT)
    runner: str | None = None
    wait: float = Field(default=0, description=f"Seconds to wait for the result (0-{MAX_WAIT:.0f})")


def _seconds(wait: float) -> float:
    """Clamp a client-supplied wait; NaN and infinities become 0 (NaN would never reach a deadline)."""
    return min(max(wait, 0.0), MAX_WAIT) if math.isfinite(wait) else 0.0


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except nodes.NodeError as e:
        raise HTTPException(e.status, e.detail) from e


def _node_token(authorization: str | None = Header(default=None)) -> str | None:
    return key_from_headers(authorization, None)


NodeToken = Annotated[str | None, Depends(_node_token)]


async def _wait_for_task(reg: nodes.NodeRegistry, task_id: str, wait: float) -> dict:
    deadline = time.monotonic() + _seconds(wait)
    while True:
        task = await run_in_threadpool(reg.get_task, task_id)
        if task is None:
            raise HTTPException(404, "Unknown task")
        if task["status"] in nodes.FINAL or time.monotonic() >= deadline:
            return task
        await asyncio.sleep(0.5)


def build_router() -> APIRouter:
    router = APIRouter()

    # ---- node-facing --------------------------------------------------------------------------------------------

    @router.post("/v1/node/register")
    def register(req: RegisterRequest, token: NodeToken) -> dict:
        return _call(nodes.registry().register, token, req.name, req.runners, req.hostname)

    @router.get("/v1/node/poll")
    async def poll(token: NodeToken, wait: float = 25.0):
        reg = nodes.registry()
        await run_in_threadpool(_call, reg.authenticate, token)
        deadline = time.monotonic() + _seconds(wait)
        while True:
            task = await run_in_threadpool(_call, reg.poll, token)  # re-checked every time: revoke/delete apply now
            if task is not None:
                return {"id": task["id"], "runner": task["runner"], "prompt": task["prompt"]}
            if time.monotonic() >= deadline:
                return Response(status_code=204)
            await asyncio.sleep(0.5)

    @router.post("/v1/node/tasks/{task_id}/result")
    def result(task_id: str, req: ResultRequest, token: NodeToken) -> dict:
        reg = nodes.registry()
        name = _call(reg.authenticate, token)
        task = _call(reg.complete, name, task_id, req.ok, req.output, req.exit_code)
        return {"id": task["id"], "status": task["status"]}

    # ---- people and services ------------------------------------------------------------------------------------

    @router.get("/v1/nodes")
    def list_nodes(who: Caller) -> list[dict]:
        return [n for n in nodes.registry().list_nodes() if who.may_use_node(n["name"])]

    @router.post("/v1/nodes/{name}/tasks")
    async def submit(name: str, req: TaskRequest, who: Caller) -> dict:
        reg = nodes.registry()
        if not who.may_use_node(name) or await run_in_threadpool(reg.get_node, name) is None:
            raise HTTPException(404, f"Unknown node '{name}'")
        task = await run_in_threadpool(_call, reg.submit, name, req.runner, req.prompt, who.key_id)
        return await _wait_for_task(reg, task["id"], req.wait) if _seconds(req.wait) else task

    @router.get("/v1/nodes/tasks/{task_id}")
    async def get_task(task_id: str, who: Caller, wait: float = 0.0) -> dict:
        reg = nodes.registry()
        task = await run_in_threadpool(reg.get_task, task_id)
        if task is None or not who.may_use_node(task["node"]):
            raise HTTPException(404, "Unknown task")
        return await _wait_for_task(reg, task_id, wait)

    @router.post("/v1/nodes/{name}/approve", dependencies=[Depends(require_api_key)])
    def approve(name: str) -> dict:
        return _call(nodes.registry().set_status, name, "approved")

    @router.post("/v1/nodes/{name}/revoke", dependencies=[Depends(require_api_key)])
    def revoke(name: str) -> dict:
        return _call(nodes.registry().set_status, name, "revoked")

    @router.delete("/v1/nodes/{name}", dependencies=[Depends(require_api_key)])
    def delete(name: str) -> dict:
        _call(nodes.registry().delete, name)
        return {"deleted": name}

    return router
