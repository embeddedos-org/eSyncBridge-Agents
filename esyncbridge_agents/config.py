"""All settings come from environment variables. Nothing secret is ever stored in the repo."""
import json
import os
from typing import Any, overload


@overload
def env(name: str, default: str) -> str: ...
@overload
def env(name: str, default: None = None) -> str | None: ...
def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def env_bool(name: str, default: bool = False) -> bool:
    value = env(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def env_list(name: str) -> list[str]:
    return [v.strip() for v in (env(name) or "").split(",") if v.strip()]


def env_json(name: str, default: Any = None) -> Any:
    value = env(name)
    if value is None:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def allow_write_tools() -> bool:
    """Tools that change data in other systems (create issue, add comment) are off unless enabled."""
    return env_bool("ALLOW_WRITE_TOOLS", False)


def api_keys() -> list[str]:
    """Keys accepted by the gateway and the MCP endpoint (comma-separated AGENT_API_KEYS).

    EOS_API_KEYS is still read as a fallback for deployments created before the rename.
    """
    return env_list("AGENT_API_KEYS") or env_list("EOS_API_KEYS")


def agent_name() -> str:
    return env("AGENT_NAME", "eSyncBridge Agent")


def org_name() -> str:
    return env("ORG_NAME", "your organization")


def system_prompt() -> str:
    default = (
        f"You are {agent_name()}, the AI assistant for {org_name()}. "
        "Be concise and accurate. Use the available tools when a question needs live data from "
        "Jira, Salesforce, GitHub or other connected systems, and say so when you could not find something."
    )
    return env("SYSTEM_PROMPT", default)
