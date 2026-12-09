"""Shared AI core. Every bot, agent and API calls ask(); swap models or providers here only."""
from __future__ import annotations

import json
import logging
from collections.abc import Callable

from . import config, tools

log = logging.getLogger(__name__)

_client = None


def _gemini():
    global _client
    if _client is None:
        from google import genai

        api_key = config.env("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        _client = genai.Client(api_key=api_key)
    return _client


def model_name() -> str:
    return config.env("GEMINI_MODEL", "gemini-2.5-flash")


def _declaration(t: tools.Tool):
    from google.genai import types

    if t.schema is not None:  # external MCP tool: pass its JSON schema through
        return types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.schema)
    decl = types.FunctionDeclaration.from_callable_with_api_option(callable=t.func)
    decl.name, decl.description = t.name, t.description
    return decl


def _run_tool(name: str, args: dict, allowed: set[str]) -> dict:
    if name not in allowed:
        return {"error": f"Tool '{name}' is not available to this agent"}
    try:
        result = tools.call(name, args)
        json.dumps(result, default=str)  # make sure it serializes
        return {"result": result}
    except Exception as e:  # noqa: BLE001 - tool errors are reported back to the model, not raised
        log.warning("Tool %s failed: %s", name, e)
        return {"error": f"{type(e).__name__}: {e}"[:1000]}


def ask(
    turns: list[tuple[str, str]],
    system_prompt: str | None = None,
    use_tools: bool = True,
    tool_filter: Callable[[str], bool] | None = None,
) -> str | None:
    """Answer a conversation.

    turns: [(role, text), ...] oldest first, role is "user" or "model".
    use_tools: let the model call registered tools (connectors and external MCP servers).
    tool_filter: optional predicate on tool names (an agent's allow-list).
    Returns None if the last turn is not from the user (nothing to answer).
    """
    from google.genai import types

    contents: list = []
    for role, text in turns:
        text = (text or "").strip()
        if not text:
            continue
        role = "model" if role in ("model", "assistant", "bot") else "user"
        if contents and contents[-1].role == role:
            contents[-1].parts[0].text += "\n" + text
        else:
            contents.append(types.Content(role=role, parts=[types.Part(text=text)]))
    if not contents or contents[-1].role != "user":
        return None

    available: list[tools.Tool] = []
    if use_tools:
        tools.load_all()
        available = [t for t in tools.available() if tool_filter is None or tool_filter(t.name)]
    allowed = {t.name for t in available}

    gen_config = types.GenerateContentConfig(system_instruction=system_prompt or config.system_prompt())
    if available:
        gen_config.tools = [types.Tool(function_declarations=[_declaration(t) for t in available])]
        gen_config.automatic_function_calling = types.AutomaticFunctionCallingConfig(disable=True)

    client = _gemini()
    max_calls = int(config.env("MAX_TOOL_CALLS", "5"))
    calls = 0
    while True:
        resp = client.models.generate_content(model=model_name(), contents=contents, config=gen_config)
        function_calls = resp.function_calls or []
        if not function_calls:
            return resp.text or "Sorry, I couldn't generate a reply."
        if calls >= max_calls:
            # Budget spent: ask once more with tools switched off so the model answers with what it has.
            final = types.GenerateContentConfig(system_instruction=gen_config.system_instruction)
            contents.append(types.Content(role="user", parts=[types.Part(
                text="Tool budget reached. Answer now with the information you already have.")]))
            resp = client.models.generate_content(model=model_name(), contents=contents, config=final)
            return resp.text or "Sorry, I couldn't generate a reply."
        contents.append(resp.candidates[0].content)
        parts = []
        for fc in function_calls:
            if calls >= max_calls:  # parallel calls beyond the budget are refused, not executed
                outcome = {"error": "Tool budget reached; this call was not executed"}
            else:
                calls += 1
                outcome = _run_tool(fc.name, dict(fc.args or {}), allowed)
            part = types.Part.from_function_response(name=fc.name, response=outcome)
            if getattr(fc, "id", None) and part.function_response is not None:
                part.function_response.id = fc.id  # pair responses with parallel calls
            parts.append(part)
        contents.append(types.Content(role="user", parts=parts))
