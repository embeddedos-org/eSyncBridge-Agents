"""All settings come from environment variables. Nothing secret is ever stored in the repo."""
from __future__ import annotations

import json
import os
from typing import overload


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


def env_int(name: str, default: int) -> int:
    value = env(name)
    try:
        return int(value) if value is not None else default
    except ValueError:
        return default


def env_list(name: str) -> list[str]:
    return [v.strip() for v in (env(name) or "").split(",") if v.strip()]


def env_json(name: str, default=None):
    value = env(name)
    if value is None:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def api_keys() -> list[str]:
    """Admin API keys for /v1/* (comma-separated SYNCBRIDGE_API_KEYS)."""
    return env_list("SYNCBRIDGE_API_KEYS")


def database_path() -> str:
    return env("SYNCBRIDGE_DB_PATH", "syncbridge.db")


def retention_days() -> int:
    """Delivery metadata and message-id links older than this are purged. Message bodies are never stored."""
    return env_int("SYNCBRIDGE_RETENTION_DAYS", 30)


def max_text_chars() -> int:
    return env_int("SYNCBRIDGE_MAX_TEXT_CHARS", 4000)
