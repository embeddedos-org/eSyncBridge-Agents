"""Anthropic Claude provider (official `anthropic` Python SDK, Messages API with a manual tool-use loop).

Env:
  ANTHROPIC_API_KEY      API key (the SDK also accepts ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile)
  ANTHROPIC_MODEL        default claude-opus-5-5
  ANTHROPIC_EFFORT       optional: low | medium | high | xhigh | max (Claude Opus 5.5 defaults to medium)
  ANTHROPIC_FALLBACKS    default true: on a safety-classifier refusal the API re-runs the request on Anthropic's
                         recommended fallback model (server-side, `fallbacks: "default"`). Set false to disable.
"""
from __future__ import annotations

import json
import os
from typing import Any

from .. import config
from .base import BUDGET_NOTE, FALLBACK_REPLY, ToolCall, ToolRunner

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16000  # non-streaming: keeps responses under SDK HTTP timeouts
REFUSAL_REPLY = "Sorry, I can't help with that request."

_client: Any = None


def client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic()  # resolves credentials from the environment
    return _client


def _text(resp: Any) -> str:
    return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()


class ClaudeProvider:
    name = "anthropic"

    def default_model(self) -> str:
        return config.env("ANTHROPIC_MODEL", DEFAULT_MODEL)

    def is_configured(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                    or os.environ.get("ANTHROPIC_PROFILE"))

    def _create(self, **params: Any) -> Any:
        c = client()
        if config.env_bool("ANTHROPIC_FALLBACKS", True):
            return c.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
        return c.messages.create(**params)

    def run(self, *, model, system, turns, tool_list, runner: ToolRunner) -> str:
        messages: list[dict[str, Any]] = [
            {"role": "assistant" if role == "model" else "user", "content": text} for role, text in turns]
        params: dict[str, Any] = {"model": model, "max_tokens": MAX_TOKENS, "system": system}
        if tool_list:
            params["tools"] = [{"name": t.name, "description": t.description[:1024], "input_schema": t.json_schema()}
                               for t in tool_list]
        effort = config.env("ANTHROPIC_EFFORT")
        if effort:
            params["output_config"] = {"effort": effort}

        while True:
            resp = self._create(messages=messages, **params)
            if resp.stop_reason == "refusal":
                return REFUSAL_REPLY
            if resp.stop_reason == "pause_turn":  # server paused a long turn: send it back to continue
                messages.append({"role": "assistant", "content": resp.content})
                continue
            tool_uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if resp.stop_reason != "tool_use" or not tool_uses:
                return _text(resp) or FALLBACK_REPLY

            messages.append({"role": "assistant", "content": resp.content})  # keep every block (thinking too)
            if runner.exhausted:
                # Every tool_use needs a tool_result; then ask for a final answer with tool use switched off.
                results: list[dict[str, Any]] = [
                    {"type": "tool_result", "tool_use_id": b.id, "content": "Tool budget reached; not executed",
                     "is_error": True} for b in tool_uses]
                messages.append({"role": "user", "content": [*results, {"type": "text", "text": BUDGET_NOTE}]})
                final = self._create(messages=messages, tool_choice={"type": "none"}, **params)
                return (REFUSAL_REPLY if final.stop_reason == "refusal" else _text(final)) or FALLBACK_REPLY

            results = []
            for b in tool_uses:
                outcome = runner(ToolCall(b.id, b.name, dict(b.input or {})))
                value = outcome.get("result", outcome.get("error"))
                block: dict[str, Any] = {"type": "tool_result", "tool_use_id": b.id,
                                         "content": value if isinstance(value, str) else json.dumps(value, default=str)}
                if "error" in outcome:
                    block["is_error"] = True
                results.append(block)
            messages.append({"role": "user", "content": results})  # all results in one user message
