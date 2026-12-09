"""Use tools from external MCP servers.

Configure servers in MCP_SERVERS (a JSON list) or MCP_SERVERS_FILE (path to a JSON file with the same list):

  [
    {"name": "linear", "url": "https://mcp.example.com/mcp",
     "headers_env": {"Authorization": "LINEAR_MCP_AUTH"},      # header -> env var holding its value
     "tools": ["list_*", "get_*"],                              # optional allow-list (glob patterns)
     "read_only": true},                                        # optional: you vouch every tool is read-only
    {"name": "files", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/srv/docs"],
     "env_passthrough": ["HOME"]}                               # stdio server launched as a subprocess
  ]

Each discovered tool is registered as "<server>__<tool>" in the shared tool registry, so it is available to every
agent (subject to the agent's tool allow-list), listed at /v1/tools, callable at /v1/tools/{name}, and re-exported
by this service's own MCP server. That makes eSyncBridge-Agents an MCP aggregator.

Safety:
  * URLs must be https:// (http:// only for localhost). Secrets are never inline: header values come from env vars.
  * A tool counts as a *write* tool unless the server marks it readOnlyHint=true or the entry sets "read_only": true,
    so by default it is hidden until ALLOW_WRITE_TOOLS=true.
  * Tool output is untrusted input to the model (prompt-injection risk). Results are size-capped.
  * Stdio servers run as subprocesses with the MCP SDK's minimal default environment plus the env vars you list
    in env_passthrough.
  * A server that is down is retried at most every RETRY_SECONDS (the gateway also re-checks in the background), and
    tools that appear or disappear are added to / removed from this service's own /mcp endpoint live.
  * Calls reuse one long-lived session per server (MCP_POOL=false switches to a fresh session per call).
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import fnmatch
import inspect
import json
import keyword
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from . import config, tools
from .connectors.http import ConnectorError

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
MAX_RESULT_CHARS = 20_000
_PY_TYPES = {"string": str, "integer": int, "number": float, "boolean": bool, "array": list, "object": dict}

_lock = threading.Lock()
_loaded_signature: str | None = None


@dataclass(frozen=True)
class ServerConfig:
    name: str
    url: str | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    headers_env: tuple[tuple[str, str], ...] = ()
    env_passthrough: tuple[str, ...] = ()
    tools: tuple[str, ...] | None = None
    read_only: bool = False
    timeout: float = 30.0

    @property
    def connector(self) -> str:
        return f"mcp:{self.name}"


def parse_servers(raw: Any) -> list[ServerConfig]:
    """Validate the MCP_SERVERS list. Invalid entries are logged and skipped, never half-loaded."""
    out: list[ServerConfig] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw if isinstance(raw, list) else []):
        try:
            if not isinstance(entry, dict):
                raise TypeError("entry must be an object")
            name = str(entry.get("name", ""))
            if not NAME_RE.match(name) or "__" in name or name in seen:
                raise ValueError("name must match [a-z][a-z0-9_]{0,31}, contain no '__', and be unique")
            url, command = entry.get("url"), entry.get("command")
            for key, kind in (("url", str), ("command", str), ("args", list), ("headers_env", dict),
                              ("env_passthrough", list), ("tools", list)):
                if entry.get(key) is not None and not isinstance(entry[key], kind):
                    raise TypeError(f"'{key}' must be a {kind.__name__}")
            if bool(url) == bool(command):
                raise ValueError("set exactly one of 'url' or 'command'")
            if url and not (url.startswith("https://") or re.match(r"^http://(localhost|127\.0\.0\.1)(:\d+)?/", url)):
                raise ValueError("url must be https:// (http:// only for localhost)")
            allow = entry.get("tools")
            out.append(ServerConfig(
                name=name, url=url, command=command,
                args=tuple(str(a) for a in entry.get("args", [])),
                headers_env=tuple((str(h), str(v)) for h, v in (entry.get("headers_env") or {}).items()),
                env_passthrough=tuple(str(v) for v in entry.get("env_passthrough", [])),
                tools=tuple(str(t) for t in allow) if allow is not None else None,
                read_only=bool(entry.get("read_only", False)),
                timeout=float(entry.get("timeout", 30)),
            ))
            seen.add(name)
        except (ValueError, TypeError, AttributeError) as e:
            log.error("MCP_SERVERS entry %d skipped: %s", i, e)
    return out


def configured_servers() -> list[ServerConfig]:
    text, path = config.env("MCP_SERVERS"), config.env("MCP_SERVERS_FILE")
    try:
        if text:
            raw = json.loads(text)
        elif path:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        else:
            return []
    except (OSError, json.JSONDecodeError) as e:
        log.error("Could not read MCP server config: %s", e)
        return []
    return parse_servers(raw)


# ---- transport + async calls ----------------------------------------------------------------------------------------

def _transport(cfg: ServerConfig, http_client: Any = None):
    """What mcp.Client connects to. Tests replace this to connect to an in-process server."""
    if cfg.url:
        from mcp.client.streamable_http import streamable_http_client

        return streamable_http_client(cfg.url, http_client=http_client)
    from mcp.client.stdio import StdioServerParameters

    env = {k: os.environ[k] for k in cfg.env_passthrough if k in os.environ}
    return StdioServerParameters(command=cfg.command or "", args=list(cfg.args), env=env)


@contextlib.asynccontextmanager
async def _session(cfg: ServerConfig):
    """An initialized MCP client session; the HTTP client we create is always closed afterwards."""
    from mcp import Client

    async with contextlib.AsyncExitStack() as stack:
        http_client = None
        if cfg.url:
            import httpx2

            headers = {h: v for h, var in cfg.headers_env if (v := config.env(var))}
            http_client = await stack.enter_async_context(httpx2.AsyncClient(
                headers=headers, timeout=httpx2.Timeout(cfg.timeout, read=max(cfg.timeout, 60))))
        client = await stack.enter_async_context(
            Client(_transport(cfg, http_client), read_timeout_seconds=cfg.timeout))
        yield client


async def _list_tools_async(cfg: ServerConfig) -> list[Any]:
    found: list[Any] = []
    async with _session(cfg) as client:
        cursor = None
        for _ in range(50):  # pagination guard
            res = await client.list_tools(cursor=cursor)
            found.extend(res.tools)
            cursor = getattr(res, "next_cursor", None)
            if not cursor:
                break
    return found


async def _call_tool_async(cfg: ServerConfig, tool: str, arguments: dict[str, Any]) -> Any:
    """One-shot call on a fresh session (used when POOL is disabled)."""
    async with _session(cfg) as client:
        return await client.call_tool(tool, arguments)


class SessionPool:
    """Long-lived MCP sessions, one per server, on a single background event loop.

    Each server gets a worker task that owns its session (MCP sessions must be opened and closed in the same task)
    and serves calls from a queue. A failed call closes the session; the next call reopens it.
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._queues: dict[ServerConfig, asyncio.Queue] = {}
        self._workers: dict[ServerConfig, asyncio.Task] = {}
        self.sessions_opened = 0  # for tests and status

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None or self._loop.is_closed():
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="mcp-pool", daemon=True).start()
                self._loop = loop
            return self._loop

    def call(self, cfg: ServerConfig, tool: str, arguments: dict[str, Any]) -> Any:
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(self._submit(cfg, tool, arguments), loop)
        try:
            return fut.result(timeout=cfg.timeout + 5)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            raise

    async def _submit(self, cfg: ServerConfig, tool: str, arguments: dict[str, Any]) -> Any:
        queue = self._queues.get(cfg)
        if queue is None or cfg not in self._workers or self._workers[cfg].done():
            queue = self._queues[cfg] = asyncio.Queue()
            self._workers[cfg] = asyncio.get_running_loop().create_task(self._worker(cfg, queue))
        result: asyncio.Future = asyncio.get_running_loop().create_future()
        await queue.put((tool, arguments, result))
        return await asyncio.wait_for(result, cfg.timeout)

    async def _worker(self, cfg: ServerConfig, queue: asyncio.Queue) -> None:
        while True:
            tool, arguments, result = await queue.get()
            try:
                async with _session(cfg) as client:
                    self.sessions_opened += 1
                    while True:
                        if not result.done():
                            try:
                                value = await asyncio.wait_for(client.call_tool(tool, arguments), cfg.timeout)
                                if not result.done():
                                    result.set_result(value)
                            except Exception as e:
                                if not result.done():
                                    result.set_exception(e)
                                raise
                        tool, arguments, result = await queue.get()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - connection lost or call failed: reopen on the next call
                if not result.done():
                    result.set_exception(e)
                log.warning("MCP session to %s reset: %s: %s", cfg.name, type(e).__name__, e)

    def reset(self) -> None:
        """Close every session (config changed, or tests)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        workers = list(self._workers.values())
        self._workers.clear()
        self._queues.clear()
        for task in workers:
            loop.call_soon_threadsafe(task.cancel)


POOL = SessionPool()


async def _with_timeout(coro, timeout: float):
    return await asyncio.wait_for(coro, timeout)


def _run(coro, timeout: float):
    """Run a coroutine from sync code (even inside an event loop) and give up after `timeout` seconds.

    The timeout is enforced inside the coroutine (asyncio.wait_for cancels it and closes the session/subprocess),
    and the worker pool is not joined, so a stuck server cannot block the caller.
    """
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(asyncio.run, _with_timeout(coro, timeout)).result(timeout=timeout + 5)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


# ---- conversion -----------------------------------------------------------------------------------------------------

def exposed_name(server: str, tool: str) -> str:
    return f"{server}__{re.sub(r'[^A-Za-z0-9_.-]', '_', tool)}"[:64]


def clean_schema(schema: dict | None) -> dict:
    schema = dict(schema or {})
    for key in ("$schema", "$id"):
        schema.pop(key, None)
    if schema.get("type") != "object":
        schema = {"type": "object", "properties": {}}
    schema.setdefault("properties", {})
    return schema


def result_value(res: Any) -> Any:
    texts = [getattr(b, "text", "") for b in (res.content or []) if getattr(b, "type", None) == "text"]
    if getattr(res, "is_error", False):
        raise ConnectorError(("\n".join(texts) or "MCP tool returned an error")[:2000])
    if getattr(res, "structured_content", None) is not None:
        value: Any = res.structured_content
    elif texts:
        value = "\n".join(texts)
    else:
        value = [f"[{getattr(b, 'type', 'content')} content omitted]" for b in (res.content or [])]
    encoded = value if isinstance(value, str) else json.dumps(value, default=str)
    if len(encoded) > MAX_RESULT_CHARS:
        return encoded[:MAX_RESULT_CHARS] + "… [truncated]"
    return value


def _make_func(cfg: ServerConfig, remote_name: str, name: str, schema: dict, description: str):
    def call(**kwargs: Any) -> Any:
        args = {k: v for k, v in kwargs.items() if v is not None}
        try:
            if config.env_bool("MCP_POOL", True):
                res = POOL.call(cfg, remote_name, args)
            else:
                res = _run(_call_tool_async(cfg, remote_name, args), timeout=cfg.timeout + 10)
        except ConnectorError:
            raise
        except Exception as e:  # transport errors become connector errors
            raise ConnectorError(f"MCP server '{cfg.name}' call failed: {type(e).__name__}: {e}") from e
        return result_value(res)

    # Give the wrapper a real signature so our own MCP server re-exports a meaningful input schema.
    props, required = schema.get("properties") or {}, set(schema.get("required") or [])
    params, annotations = [], {}
    for pname, pschema in props.items():
        if not pname.isidentifier() or keyword.iskeyword(pname) or pname.startswith("_"):
            continue  # not expressible as a Python keyword argument; still in the JSON schema used by the model
        json_type = (pschema or {}).get("type")
        if isinstance(json_type, list):  # e.g. ["string", "null"]
            json_type = next((t for t in json_type if t != "null"), None)
        py: Any = _PY_TYPES.get(json_type, Any) if isinstance(json_type, str) else Any
        if pname in required:
            params.append(inspect.Parameter(pname, inspect.Parameter.KEYWORD_ONLY, annotation=py))
            annotations[pname] = py
        else:
            params.append(inspect.Parameter(pname, inspect.Parameter.KEYWORD_ONLY, default=None, annotation=py | None))
            annotations[pname] = py | None
    call.__name__ = name
    call.__qualname__ = name
    call.__doc__ = description
    call.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
    call.__annotations__ = annotations
    return call


def register_server(cfg: ServerConfig, remote_tools: list[Any]) -> list[str]:
    tools.unregister_connector(cfg.connector)
    tools.register_connector(cfg.connector, f"External MCP server '{cfg.name}'", tuple(v for _, v in cfg.headers_env))
    names = []
    for rt in remote_tools:
        if cfg.tools is not None and not any(fnmatch.fnmatch(rt.name, p) for p in cfg.tools):
            continue
        name = exposed_name(cfg.name, rt.name)
        if tools.get_any(name) is not None:
            log.warning("MCP tool %s skipped: name collision", name)
            continue
        schema = clean_schema(getattr(rt, "input_schema", None))
        description = (rt.description or rt.name)[:1024]
        hint = getattr(getattr(rt, "annotations", None), "read_only_hint", None)
        writes = not (cfg.read_only or hint is True)
        tools.register_tool(tools.Tool(name, _make_func(cfg, rt.name, name, schema, description), cfg.connector,
                                       writes, f"[{cfg.name}] {description}", schema))
        names.append(name)
    return names


RETRY_SECONDS = 300
_retry_at: dict[str, float] = {}  # server name -> when to retry discovery after a failure


def reset() -> None:
    """Forget discovery state (tests, or to force a full re-discovery)."""
    global _loaded_signature
    with _lock:
        _loaded_signature = None
        _retry_at.clear()
    POOL.reset()


def load(force: bool = False) -> None:
    """Discover tools once per config; retry servers that failed, at most every RETRY_SECONDS."""
    global _loaded_signature
    servers = configured_servers()
    signature = repr(servers)
    now = time.time()
    with _lock:
        if force or signature != _loaded_signature:
            if _loaded_signature is not None:
                POOL.reset()  # config changed: drop sessions to old server definitions
            _loaded_signature = signature
            _retry_at.clear()
            todo = servers
            current = {c.connector for c in servers}
            for c in tools.connectors():  # drop servers removed from the config
                if c.name.startswith("mcp:") and c.name not in current:
                    tools.unregister_connector(c.name)
        else:
            todo = [c for c in servers if _retry_at.get(c.name, float("inf")) <= now]
            if not todo:
                return
        for cfg in todo:
            _retry_at.pop(cfg.name, None)
    for cfg in todo:
        try:
            remote = _run(_list_tools_async(cfg), timeout=cfg.timeout + 10)
            names = register_server(cfg, remote)
            log.info("MCP server %s: %d tool(s) registered", cfg.name, len(names))
        except Exception as e:  # noqa: BLE001 - one bad server must not break the others
            tools.unregister_connector(cfg.connector)
            with _lock:
                _retry_at[cfg.name] = time.time() + RETRY_SECONDS
            log.error("MCP server %s unavailable (retry in %ss): %s: %s", cfg.name, RETRY_SECONDS,
                      type(e).__name__, e)


def status() -> list[dict]:
    return [{"name": c.name, "transport": "http" if c.url else "stdio",
             "tools": [t.name for t in tools.all_tools() if t.connector == c.connector]}
            for c in configured_servers()]
