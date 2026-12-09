"""Shared AI core. Every bot, agent and API calls ask(); providers (Gemini, Claude, OpenAI, OpenAI-compatible)
live in providers/ and run their own tool-calling loop through a shared ToolRunner (allow-list + budget)."""
from __future__ import annotations

import logging
from collections.abc import Callable

from . import config, providers, tools

log = logging.getLogger(__name__)


def model_name(provider: str | None = None) -> str:
    """The model a provider uses by default (service-wide default provider if none given)."""
    return providers.get(provider).default_model()


def ask(
    turns: list[tuple[str, str]],
    system_prompt: str | None = None,
    use_tools: bool = True,
    tool_filter: Callable[[str], bool] | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> str | None:
    """Answer a conversation.

    turns: [(role, text), ...] oldest first, role is "user" or "model"/"assistant".
    use_tools: let the model call registered tools (connectors and external MCP servers).
    tool_filter: optional predicate on tool names (an agent's allow-list).
    provider/model: which AI to use (defaults: AI_PROVIDER and that provider's model setting).
    Returns None if the last turn is not from the user (nothing to answer).
    """
    cleaned: list[tuple[str, str]] = []
    for role, text in turns:
        text = (text or "").strip()
        if not text:
            continue
        role = "model" if role in ("model", "assistant", "bot") else "user"
        if cleaned and cleaned[-1][0] == role:
            cleaned[-1] = (role, cleaned[-1][1] + "\n" + text)
        else:
            cleaned.append((role, text))
    if not cleaned or cleaned[-1][0] != "user":
        return None

    available: list[tools.Tool] = []
    if use_tools:
        tools.load_all()
        available = [t for t in tools.available() if tool_filter is None or tool_filter(t.name)]
    runner = providers.ToolRunner({t.name for t in available}, int(config.env("MAX_TOOL_CALLS", "5")))
    chosen = providers.get(provider)
    return chosen.run(model=model or chosen.default_model(), system=system_prompt or config.system_prompt(),
                      turns=cleaned, tool_list=available, runner=runner)
