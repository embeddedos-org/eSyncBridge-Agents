"""Shared AI core for every EoS bot (Slack, Google Chat, Salesforce, Jira...).

Each platform adapter turns its own messages into a list of (role, text) turns,
where role is "user" or "model", and calls ask().
"""
import os

from google import genai
from google.genai import types

MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
DEFAULT_SYSTEM_PROMPT = (
    "You are the EoS assistant for the Embedded Operating Systems Research Foundation (EoS). "
    "Be concise, accurate and helpful."
)

_client = None


def client():
    global _client
    if _client is None:
        _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


def ask(turns, system_prompt=None):
    """turns: list of (role, text) oldest first; role is 'user' or 'model'. Returns reply text."""
    contents = []
    for role, text in turns:
        text = (text or "").strip()
        if not text:
            continue
        if contents and contents[-1].role == role:
            contents[-1].parts[0].text += "\n" + text
        else:
            contents.append(types.Content(role=role, parts=[types.Part(text=text)]))
    if not contents or contents[-1].role != "user":
        return None
    resp = client().models.generate_content(
        model=MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_prompt or os.environ.get("SYSTEM_PROMPT") or DEFAULT_SYSTEM_PROMPT
        ),
    )
    return resp.text or "Sorry, I couldn't generate a reply."
