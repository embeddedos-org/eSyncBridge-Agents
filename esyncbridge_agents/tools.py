"""Tool registry shared by every surface (bots, gateway, MCP).

A connector module registers plain Python functions with @tool(...). The same function is then:
  * offered to Gemini for function calling,
  * listed and callable through the gateway at /v1/tools,
  * exposed as an MCP tool at /mcp.
Type hints and the docstring become the tool's schema and description, so keep both accurate.
"""
from __future__ import annotations

import inspect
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

    def parameters(self) -> dict[str, dict[str, Any]]:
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


def register_connector(name: str, description: str, required_env: tuple[str, ...]) -> Connector:
    connector = Connector(name, description, required_env)
    _CONNECTORS[name] = connector
    return connector


def tool(connector: str, writes: bool = False):
    """Register a function as a tool belonging to a connector."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        name = func.__name__
        if name in _TOOLS:
            raise ValueError(f"Duplicate tool name: {name}")
        description = inspect.getdoc(func) or name
        _TOOLS[name] = Tool(name, func, connector, writes, description)
        return func

    return decorator


def connectors() -> list[Connector]:
    return list(_CONNECTORS.values())


def available(include_writes: bool | None = None) -> list[Tool]:
    """Tools whose connector is configured. Write tools only if ALLOW_WRITE_TOOLS is on."""
    if include_writes is None:
        include_writes = config.allow_write_tools()
    out = []
    for t in _TOOLS.values():
        c = _CONNECTORS.get(t.connector)
        if c is None or not c.is_configured():
            continue
        if t.writes and not include_writes:
            continue
        out.append(t)
    return out


def get(name: str) -> Tool | None:
    t = _TOOLS.get(name)
    return t if t and t in available() else None


def call(name: str, arguments: dict[str, Any] | None = None) -> Any:
    t = get(name)
    if t is None:
        raise KeyError(f"Tool '{name}' is not available")
    return t.func(**(arguments or {}))


def load_all() -> None:
    """Import every connector so its tools register. Safe to call more than once."""
    from . import connectors  # noqa: F401
