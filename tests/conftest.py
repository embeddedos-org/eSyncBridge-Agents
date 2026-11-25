import os

import pytest

# Make sure no real credentials from the developer's shell leak into tests.
for var in list(os.environ):
    if var.startswith(("JIRA_", "SF_", "GITHUB_", "SLACK_", "GEMINI_", "GOOGLE_CHAT_", "EOS_", "ALLOW_WRITE")):
        os.environ.pop(var)

API_KEY = "test-key-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("EOS_API_KEYS", f"other-key,{API_KEY}")
    from fastapi.testclient import TestClient

    from eos_agent.gateway.app import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture
def fake_ai(monkeypatch):
    calls = []

    def fake_ask(turns, system_prompt=None, use_tools=True):
        calls.append({"turns": turns, "system_prompt": system_prompt, "use_tools": use_tools})
        return "fake answer"

    from eos_agent import ai

    monkeypatch.setattr(ai, "ask", fake_ask)
    return calls
