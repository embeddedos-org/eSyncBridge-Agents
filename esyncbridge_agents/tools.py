"""Tool registry shared by every surface (bots, gateway, MCP).

A connector module registers plain Python functions with @tool(...). Tools discovered on external MCP servers
(see mcp_client.py) are registered with register_tool() and carry their JSON schema. Every tool is then:
  * offered to Gemini for function calling,
  * listed and callable through the gateway at /v1/tools,
  * exposed as an MCP tool at /mcp.
Type hints and the docstring become the tool's schema and description, so keep both accurate.
"""
from __future__ import annotations

import inspect
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from . import config


@dataclass(frozen=True)
class Tool:
    name: str
    func: Callable[..., Any]
    connector: str
    writes: bool
    description: str
    schema: dict[str, Any] | None = None  # JSON schema for tools from external MCP servers

    def parameters(self) -> dict[str, dict[str, Any]]:
        if self.schema is not None:
            props = self.schema.get("properties") or {}
            required = set(self.schema.get("required") or [])
            return {k: {"type": (v or {}).get("type", "any"), "required": k in required} for k, v in props.items()}
        params = {}
        for p in inspect.signature(self.func).parameters.values():
            annotation = p.annotation
            params[p.name] = {
                "type": getattr(annotation, "__name__", str(annotation)),
                "required": p.default is inspect.Parameter.empty,
                **({} if p.default is inspect.Parameter.empty else {"default": p.default}),
            }
        return params


@dataclass(frozen=True)
class Connector:
    name: str
    description: str
    required_env: tuple[str, ...]

    def is_configured(self) -> bool:
        return all(config.env(v) for v in self.required_env)


_TOOLS: dict[str, Tool] = {}
_CONNECTORS: dict[str, Connector] = {}
_LOCK = threading.RLock()  # MCP re-discovery can change the registry while requests read it


def register_connector(name: str, description: str, required_env: tuple[str, ...]) -> Connector:
    connector = Connector(name, description, required_env)
    with _LOCK:
        _CONNECTORS[name] = connector
    return connector


def tool(connector: str, writes: bool = False):
    """Register a function as a tool belonging to a connector."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        name = func.__name__
        if name in _TOOLS:
            raise ValueError(f"Duplicate tool name: {name}")
        description = inspect.getdoc(func) or name
        with _LOCK:
            _TOOLS[name] = Tool(name, func, connector, writes, description)
        return func

    return decorator


def register_tool(t: Tool) -> None:
    """Register a prebuilt tool (used for tools discovered on external MCP servers)."""
    with _LOCK:
        if t.name in _TOOLS:
            raise ValueError(f"Duplicate tool name: {t.name}")
        _TOOLS[t.name] = t


def unregister_connector(name: str) -> None:
    """Remove a connector and all its tools (used when re-discovering an external MCP server)."""
    with _LOCK:
        _CONNECTORS.pop(name, None)
        for tool_name in [n for n, t in _TOOLS.items() if t.connector == name]:
            del _TOOLS[tool_name]


def connectors() -> list[Connector]:
    with _LOCK:
        return list(_CONNECTORS.values())


def available(include_writes: bool | None = None) -> list[Tool]:
    """Tools whose connector is configured. Write tools only if ALLOW_WRITE_TOOLS is on."""
    if include_writes is None:
        include_writes = config.allow_write_tools()
    with _LOCK:
        snapshot, conns = list(_TOOLS.values()), dict(_CONNECTORS)
    out = []
    for t in snapshot:
        c = conns.get(t.connector)
        if c is None or not c.is_configured():
            continue
        if t.writes and not include_writes:
            continue
        out.append(t)
    return out


def all_tools() -> list[Tool]:
    """Every registered tool, configured or not (for status pages)."""
    with _LOCK:
        return list(_TOOLS.values())


def get_any(name: str) -> Tool | None:
    """A registered tool by name, regardless of configuration or write opt-in."""
    return _TOOLS.get(name)


def get(name: str) -> Tool | None:
    t = _TOOLS.get(name)
    return t if t and t in available() else None


def call(name: str, arguments: dict[str, Any] | None = None) -> Any:
    t = get(name)
    if t is None:
        raise KeyError(f"Tool '{name}' is not available")
    return t.func(**(arguments or {}))


def load_all() -> None:
    """Import every connector and discover external MCP servers so their tools register. Safe to call repeatedly."""
    from . import connectors, mcp_client  # noqa: F401

    mcp_client.load()
