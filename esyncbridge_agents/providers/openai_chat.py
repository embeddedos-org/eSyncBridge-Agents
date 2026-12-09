"""OpenAI (ChatGPT models) and OpenAI-compatible providers, via the official `openai` SDK (Chat Completions + tools).

"openai":            OPENAI_API_KEY, OPENAI_MODEL (default gpt-5; set it to the model your account uses),
                     optional OPENAI_BASE_URL.
"openai_compatible": any server speaking the OpenAI Chat Completions API, e.g. a local Ollama
                     (OPENAI_COMPAT_BASE_URL=http://localhost:11434/v1), LM Studio or vLLM. $0 when self-hosted.
                     OPENAI_COMPAT_BASE_URL and OPENAI_COMPAT_MODEL required; OPENAI_COMPAT_API_KEY optional.
                     The model must support tool calling for agents that use tools.
"""
from __future__ import annotations

import json
from typing import Any

from .. import config
from .base import BUDGET_NOTE, FALLBACK_REPLY, ToolCall, ToolRunner, as_text


class OpenAIChatProvider:
    def __init__(self, name: str = "openai", prefix: str = "OPENAI", default_model: str | None = "gpt-5"):
        self.name = name
        self._prefix = prefix
        self._default_model = default_model
        self._client: Any = None

    def _env(self, key: str, default: str | None = None) -> str | None:
        return config.env(f"{self._prefix}_{key}", default)

    def default_model(self) -> str:
        model = self._env("MODEL", self._default_model)
        if not model:
            raise RuntimeError(f"{self._prefix}_MODEL is not set")
        return model

    def is_configured(self) -> bool:
        if self.name == "openai":
            return bool(self._env("API_KEY"))
        return bool(self._env("BASE_URL") and self._env("MODEL"))

    def client(self):
        if self._client is None:
            import openai

            self._client = openai.OpenAI(
                api_key=self._env("API_KEY") or ("not-needed" if self.name != "openai" else None),
                base_url=self._env("BASE_URL"))
        return self._client

    def run(self, *, model, system, turns, tool_list, runner: ToolRunner) -> str:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        messages += [{"role": "assistant" if role == "model" else "user", "content": text} for role, text in turns]
        params: dict[str, Any] = {"model": model}
        if tool_list:
            params["tools"] = [{"type": "function", "function": {
                "name": t.name, "description": t.description[:1024], "parameters": t.json_schema()}}
                for t in tool_list]
        c = self.client()
        while True:
            resp = c.chat.completions.create(messages=messages, **params)
            msg = resp.choices[0].message
            calls = msg.tool_calls or []
            if not calls:
                return (msg.content or "").strip() or FALLBACK_REPLY
            messages.append(msg.model_dump(exclude_none=True))
            if runner.exhausted:
                for tc in calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id,
                                     "content": "Tool budget reached; not executed"})
                messages.append({"role": "user", "content": BUDGET_NOTE})
                final = c.chat.completions.create(messages=messages, tool_choice="none", **params)
                return (final.choices[0].message.content or "").strip() or FALLBACK_REPLY
            for tc in calls:
                fn = getattr(tc, "function", None)
                try:
                    args = json.loads(fn.arguments or "{}") if fn else {}
                    outcome = runner(ToolCall(tc.id, fn.name if fn else "", args if isinstance(args, dict) else {}))
                except json.JSONDecodeError:
                    outcome = {"error": "Tool arguments were not valid JSON"}
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": as_text(outcome)})
