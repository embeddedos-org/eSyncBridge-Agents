"""Multiple named agents on one AI core.

Define agents in AGENTS_JSON (a JSON list) or AGENTS_FILE (path to a JSON file with the same list):

  [
    {"name": "hr", "description": "HR policies and people questions",
     "system_prompt": "You are the HR assistant for Example Corp. ...",
     "tools": [],                              # glob patterns over tool names; [] = no tools
     "channels": ["slack:C0HR", "teams:T/C"]}, # optional: where the !hr trigger works in bridged channels
    {"name": "eng", "description": "Engineering helper",
     "tools": ["github_*", "jira_*", "linear__*"]}
  ]

A built-in "default" agent always exists: the service-wide prompt (SYSTEM_PROMPT / ORG_NAME) and every available
tool. An entry named "default" overrides it.

Use an agent from:
  * REST:            POST /v1/chat {"agent": "hr", "messages": [...]}     ; list: GET /v1/agents
  * MCP:             ask_agent(question, agent="hr")                     ; list: list_agents()
  * bridged chats:   "!hr <question>"  ("!ask <question>" = default agent), see syncbridge/agents.py
"""
from __future__ import annotations

import fnmatch
import json
import logging
import re
from dataclasses import dataclass

from . import ai, config, providers

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
DEFAULT = "default"


@dataclass(frozen=True)
class Agent:
    name: str
    description: str
    system_prompt: str | None  # None = service-wide default prompt
    tools: tuple[str, ...] | None  # None = all available tools; () = no tools
    channels: tuple[str, ...] | None = None  # None = any allow-listed channel
    provider: str | None = None  # gemini | anthropic | openai | openai_compatible (None = AI_PROVIDER)
    model: str | None = None  # None = the provider's default model

    def allows_tool(self, tool_name: str) -> bool:
        """Glob match. A pattern without "__" never matches an MCP tool ("<server>__<tool>"), so "jira_*" cannot
        reach tools of an MCP server named "jira_cloud"; allow those explicitly, e.g. "jira_cloud__*"."""
        if self.tools is None:
            return True
        return any(fnmatch.fnmatchcase(tool_name, p) and ("__" in p or "__" not in tool_name) for p in self.tools)

    def allows_channel(self, channel: str) -> bool:
        return self.channels is None or channel in self.channels

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description,
                "provider": providers.resolve_name(self.provider), "model": self.resolved_model(),
                "tools": list(self.tools) if self.tools is not None else "*",
                "channels": list(self.channels) if self.channels is not None else "*"}

    def resolved_model(self) -> str | None:
        try:
            return self.model or providers.get(self.provider).default_model()
        except (KeyError, RuntimeError):
            return self.model


def _raw_config() -> list:
    text, path = config.env("AGENTS_JSON"), config.env("AGENTS_FILE")
    try:
        if text:
            return json.loads(text)
        if path:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.error("Could not read agent config: %s", e)
    return []


def all_agents() -> dict[str, Agent]:
    agents = {DEFAULT: Agent(DEFAULT, "General assistant with every available tool", None, None)}
    raw = _raw_config()
    for i, entry in enumerate(raw if isinstance(raw, list) else []):
        try:
            name = str(entry.get("name", ""))
            if not NAME_RE.match(name):
                raise ValueError("name must match [a-z][a-z0-9_-]{0,31}")
            tools_cfg, channels = entry.get("tools"), entry.get("channels")
            if entry.get("provider"):
                providers.get(str(entry["provider"]))  # unknown provider -> KeyError -> entry skipped
            agents[name] = Agent(
                name=name,
                description=str(entry.get("description", ""))[:300],
                system_prompt=entry.get("system_prompt") or None,
                tools=tuple(str(t) for t in tools_cfg) if tools_cfg is not None else None,
                channels=tuple(str(c) for c in channels) if channels is not None else None,
                provider=str(entry["provider"]) if entry.get("provider") else None,
                model=str(entry["model"]) if entry.get("model") else None,
            )
        except (AttributeError, ValueError, TypeError, KeyError) as e:
            log.error("AGENTS_JSON entry %d skipped: %s", i, e)
    return agents


def get(name: str | None) -> Agent | None:
    return all_agents().get(name or DEFAULT)


def ask(name: str | None, turns: list[tuple[str, str]], use_tools: bool = True,
        system_prompt: str | None = None) -> str | None:
    """Ask a named agent. `system_prompt` overrides the agent's prompt for this call only."""
    agent = get(name)
    if agent is None:
        raise KeyError(f"Unknown agent '{name}'")
    return ai.ask(turns, system_prompt=system_prompt or agent.system_prompt,
                  use_tools=use_tools and agent.tools != (), tool_filter=agent.allows_tool,
                  provider=agent.provider, model=agent.model)
