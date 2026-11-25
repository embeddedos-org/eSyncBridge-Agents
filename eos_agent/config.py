"""All settings come from environment variables. Nothing secret is ever stored in the repo."""
import os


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


def allow_write_tools() -> bool:
    """Tools that change data in other systems (create issue, add comment) are off unless enabled."""
    return env_bool("ALLOW_WRITE_TOOLS", False)


def api_keys() -> list[str]:
    """Keys accepted by the gateway and the MCP endpoint (comma-separated EOS_API_KEYS)."""
    return env_list("EOS_API_KEYS")


DEFAULT_SYSTEM_PROMPT = (
    "You are the EoS Agent for the Embedded Operating Systems Research Foundation (EoS), "
    "an open-source nonprofit building the embedded open operating system for physical AI. "
    "Be concise and accurate. Use the available tools when a question needs live data from "
    "Jira, Salesforce, GitHub or other connected systems, and say so when you could not find something."
)


def system_prompt() -> str:
    return env("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)
