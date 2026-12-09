"""Google Gemini provider (google-genai SDK). Env: GEMINI_API_KEY, GEMINI_MODEL (default gemini-2.5-flash)."""
from __future__ import annotations

from typing import Any

from .. import config, tools
from .base import BUDGET_NOTE, FALLBACK_REPLY, ToolCall, ToolRunner

_client: Any = None


def client():
    global _client
    if _client is None:
        from google import genai

        api_key = config.env("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        _client = genai.Client(api_key=api_key)
    return _client


def _declaration(t: tools.Tool):
    from google.genai import types

    if t.schema is not None:  # external MCP tool: pass its JSON schema through
        return types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.schema)
    decl = types.FunctionDeclaration.from_callable_with_api_option(callable=t.func)
    decl.name, decl.description = t.name, t.description
    return decl


class GeminiProvider:
    name = "gemini"

    def default_model(self) -> str:
        return config.env("GEMINI_MODEL", "gemini-2.5-flash")

    def is_configured(self) -> bool:
        return bool(config.env("GEMINI_API_KEY"))

    def run(self, *, model, system, turns, tool_list, runner: ToolRunner) -> str:
        from google.genai import types

        contents: list = []
        for role, text in turns:
            role = "model" if role == "model" else "user"
            if contents and contents[-1].role == role:
                contents[-1].parts[0].text += "\n" + text
            else:
                contents.append(types.Content(role=role, parts=[types.Part(text=text)]))
        gen_config = types.GenerateContentConfig(system_instruction=system)
        if tool_list:
            gen_config.tools = [types.Tool(function_declarations=[_declaration(t) for t in tool_list])]
            gen_config.automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)
        c = client()
        while True:
            resp = c.models.generate_content(model=model, contents=contents, config=gen_config)
            calls = resp.function_calls or []
            if not calls:
                return resp.text or FALLBACK_REPLY
            if runner.exhausted:  # budget spent: one more call with tools off so the model answers
                contents.append(types.Content(role="user", parts=[types.Part(text=BUDGET_NOTE)]))
                final = types.GenerateContentConfig(system_instruction=system)
                return c.models.generate_content(model=model, contents=contents, config=final).text or FALLBACK_REPLY
            contents.append(resp.candidates[0].content)
            parts = []
            for fc in calls:
                outcome = runner(ToolCall(getattr(fc, "id", None) or "", fc.name or "", dict(fc.args or {})))
                part = types.Part.from_function_response(name=fc.name or "", response=outcome)
                if getattr(fc, "id", None) and part.function_response is not None:
                    part.function_response.id = fc.id  # pair responses with parallel calls
                parts.append(part)
            contents.append(types.Content(role="user", parts=parts))
