"""Shared pieces for AI providers: the tool-call runner that enforces an agent's allow-list and the tool budget."""
from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .. import tools

log = logging.getLogger(__name__)

BUDGET_NOTE = "Tool budget reached. Answer now with the information you already have."
FALLBACK_REPLY = "Sorry, I couldn't generate a reply."


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


class ToolRunner:
    """Executes tool calls for one answer: only allowed tools, at most `max_calls`, errors returned not raised."""

    def __init__(self, allowed: set[str], max_calls: int, call: Callable[[str, dict], Any] = tools.call):
        self.allowed = allowed
        self.max_calls = max_calls
        self.calls = 0
        self._call = call

    @property
    def exhausted(self) -> bool:
        return self.calls >= self.max_calls

    def __call__(self, tc: ToolCall) -> dict[str, Any]:
        if self.exhausted:  # parallel calls beyond the budget are refused, not executed
            return {"error": "Tool budget reached; this call was not executed"}
        self.calls += 1
        if tc.name not in self.allowed:
            return {"error": f"Tool '{tc.name}' is not available to this agent"}
        try:
            result = self._call(tc.name, tc.args)
            json.dumps(result, default=str)
            return {"result": result}
        except Exception as e:  # noqa: BLE001 - tool errors go back to the model
            log.warning("Tool %s failed: %s", tc.name, e)
            return {"error": f"{type(e).__name__}: {e}"[:1000]}


def as_text(outcome: dict[str, Any]) -> str:
    """Tool outcome as a string for providers that take text tool results."""
    value = outcome.get("result", outcome.get("error"))
    return value if isinstance(value, str) else json.dumps(value, default=str)


class Provider(Protocol):
    name: str

    def default_model(self) -> str: ...

    def is_configured(self) -> bool: ...

    def run(self, *, model: str, system: str, turns: list[tuple[str, str]], tool_list: list[tools.Tool],
            runner: ToolRunner) -> str: ...
