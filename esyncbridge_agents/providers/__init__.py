"""AI provider registry. Each agent can pick a provider and model (AGENTS_JSON "provider"/"model").

  gemini             Google Gemini API (default provider, AI_PROVIDER)
  anthropic          Claude, via the official anthropic SDK
  openai             ChatGPT models, via the official openai SDK
  openai_compatible  any OpenAI-compatible server (Ollama, LM Studio, vLLM...), e.g. a free local model

Google Antigravity is an IDE without a documented headless API, so it is not a provider; use "gemini" (API) or the
Gemini CLI on a node (see nodes.py).
"""
from __future__ import annotations

from .. import config
from .anthropic_claude import ClaudeProvider
from .base import Provider, ToolCall, ToolRunner
from .gemini import GeminiProvider
from .openai_chat import OpenAIChatProvider

ALIASES = {"claude": "anthropic", "chatgpt": "openai", "google": "gemini", "ollama": "openai_compatible"}

_PROVIDERS: dict[str, Provider] = {
    "gemini": GeminiProvider(),
    "anthropic": ClaudeProvider(),
    "openai": OpenAIChatProvider(),
    "openai_compatible": OpenAIChatProvider("openai_compatible", "OPENAI_COMPAT", None),
}


def names() -> list[str]:
    return list(_PROVIDERS)


def resolve_name(name: str | None) -> str:
    raw = (name or config.env("AI_PROVIDER", "gemini") or "gemini").strip().lower()
    return ALIASES.get(raw, raw)


def get(name: str | None) -> Provider:
    resolved = resolve_name(name)
    if resolved not in _PROVIDERS:
        raise KeyError(f"Unknown AI provider '{name}'. Available: {', '.join(_PROVIDERS)}")
    return _PROVIDERS[resolved]


def status() -> list[dict]:
    return [{"provider": n, "configured": p.is_configured()} for n, p in _PROVIDERS.items()]


__all__ = ["Provider", "ToolCall", "ToolRunner", "get", "names", "resolve_name", "status"]
