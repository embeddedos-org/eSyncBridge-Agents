"""Shared AI core. Every bot and API calls ask(); swap models or providers here only."""
from __future__ import annotations

import logging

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


def ask(
    turns: list[tuple[str, str]],
    system_prompt: str | None = None,
    use_tools: bool = True,
) -> str | None:
    """Answer a conversation.

    turns: [(role, text), ...] oldest first, role is "user" or "model".
    use_tools: let the model call registered connector tools (Jira, Salesforce, GitHub...).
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

    gen_config = types.GenerateContentConfig(
        system_instruction=system_prompt or config.system_prompt(),
    )
    if use_tools:
        tools.load_all()
        funcs = [t.func for t in tools.available()]
        if funcs:
            gen_config.tools = funcs
            gen_config.automatic_function_calling = types.AutomaticFunctionCallingConfig(
                maximum_remote_calls=int(config.env("MAX_TOOL_CALLS", "5"))
            )

    resp = _gemini().models.generate_content(model=model_name(), contents=contents, config=gen_config)
    return resp.text or "Sorry, I couldn't generate a reply."
