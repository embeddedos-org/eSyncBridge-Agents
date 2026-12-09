import os

import pytest

# Make sure no real credentials from the developer's shell leak into tests.
for var in list(os.environ):
    if var.startswith(("JIRA_", "SF_", "GITHUB_", "SLACK_", "GEMINI_", "GOOGLE_CHAT_", "EOS_", "ALLOW_WRITE",
                       "SYNC_", "SYNCBRIDGE_", "WEBEX_", "ZOOM_", "MS_", "TEAMS_", "OUTLOOK_", "AGENT", "ORG_NAME",
                       "SYSTEM_PROMPT", "ANTHROPIC_", "OPENAI_", "AI_PROVIDER", "MCP_", "NODE")):
        os.environ.pop(var)

API_KEY = "test-key-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("AGENT_API_KEYS", f"other-key,{API_KEY}")
    from fastapi.testclient import TestClient

    from esyncbridge_agents.gateway.app import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture
def auth():
    return {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture
def fake_ai(monkeypatch):
    calls = []

    def fake_ask(turns, system_prompt=None, use_tools=True, tool_filter=None, provider=None, model=None):
        calls.append({"turns": turns, "system_prompt": system_prompt, "use_tools": use_tools,
                      "tool_filter": tool_filter, "provider": provider, "model": model})
        return "fake answer"

    from esyncbridge_agents import ai

    monkeypatch.setattr(ai, "ask", fake_ask)
    return calls


# ---- SyncBridge test helpers ------------------------------------------------------------------------------------

from syncbridge.connectors.base import Connector, DeliveryError
from syncbridge.models import CanonicalMessage, Platform
from syncbridge.store import Store

SYNC_API_KEY = "test-admin-key"


class FakeConnector(Connector):
    """Records sends; returns ids like '<platform>-1'. Can be told to fail."""

    def __init__(self, platform, can_send=True, fail_times=0, retryable=True):
        self.platform = platform
        self.can_send = can_send
        self.sent = []
        self.fail_times = fail_times
        self.retryable = retryable

    def is_configured(self):
        return True

    def send(self, channel_id, out):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise DeliveryError("boom", retryable=self.retryable)
        self.sent.append((channel_id, out))
        return f"{self.platform}-{len(self.sent)}"


@pytest.fixture
def store():
    s = Store(":memory:")
    yield s
    s.close()


@pytest.fixture
def fakes():
    return {p: FakeConnector(p) for p in Platform}


def make_msg(platform=Platform.SLACK, channel="C1", mid="1.0", text="hello", **kw):
    return CanonicalMessage(platform=platform, channel_id=channel, message_id=mid, sender_id="U1",
                            sender_name="Ada", text=text, **kw)
