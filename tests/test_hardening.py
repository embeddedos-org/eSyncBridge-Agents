"""Regression tests for issues found in the independent code review."""
import asyncio
import json
import time
from typing import ClassVar

import pytest
import requests
from conftest import SYNC_API_KEY, FakeConnector, make_msg
from fastapi.testclient import TestClient

from esyncbridge_agents import agents, ai, mcp_client, tools
from esyncbridge_agents.connectors import jira
from esyncbridge_agents.connectors.http import ConnectorError
from esyncbridge_agents.providers import gemini as gemini_provider
from syncbridge.app import MAX_WEBHOOK_BYTES, create_app
from syncbridge.connectors import email_common
from syncbridge.connectors.base import DeliveryError, safe_equals
from syncbridge.connectors.google_chat import GoogleChatConnector
from syncbridge.connectors.outlook import OutlookConnector
from syncbridge.connectors.slack import SlackConnector, slack_to_plain
from syncbridge.connectors.teams import TeamsConnector
from syncbridge.connectors.webex import WebexConnector
from syncbridge.engine import SyncEngine
from syncbridge.models import ChannelRef, Platform

S, W, G = Platform.SLACK, Platform.WEBEX, Platform.GOOGLE_CHAT


@pytest.fixture
def sync_client(monkeypatch, store, fakes):
    monkeypatch.setenv("SYNCBRIDGE_API_KEYS", SYNC_API_KEY)
    monkeypatch.setenv("SYNC_SLACK_SIGNING_SECRET", "s3cret")
    monkeypatch.setenv("SYNC_SLACK_BOT_TOKEN", "x")
    monkeypatch.setenv("TEAMS_CLIENT_STATE", "cs")
    for k in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"):
        monkeypatch.setenv(k, "x")
    connectors = {**fakes, S: SlackConnector(), Platform.TEAMS: TeamsConnector()}
    with TestClient(create_app(store=store, connectors=connectors, agent=None)) as c:
        yield c


# ---- webhook robustness: 4xx, never 500 ---------------------------------------------------------------------------

def test_safe_equals_never_raises():
    assert safe_equals("abc", "abc") and not safe_equals("v0=abc", "v0=\xe9") and not safe_equals(None, "x")


def test_non_ascii_signature_is_401_not_500(sync_client):
    r = sync_client.post("/webhooks/slack", content=b"{}", headers={
        "X-Slack-Request-Timestamp": str(int(time.time())), "X-Slack-Signature": "v0=\xe9".encode("latin-1")})
    assert r.status_code == 401
    r = sync_client.get("/v1/bridges", headers={"X-API-Key": "k\xe9y".encode("latin-1")})
    assert r.status_code == 401


@pytest.mark.parametrize("body", [b"[]", b'{"value":"x"}', b'{"value":5}', b'{"value":[1]}'])
def test_malformed_graph_payloads_are_rejected_cleanly(sync_client, body):
    assert sync_client.post("/webhooks/teams", content=body).status_code in (400, 401)


def test_oversized_body_rejected_from_content_length(sync_client):
    r = sync_client.post("/webhooks/slack", content=b"x" * (MAX_WEBHOOK_BYTES + 1))
    assert r.status_code == 413


def test_graph_resource_must_match_exactly():
    assert TeamsConnector.resource_path("teams('t')/channels('c')/messages('1')") == \
        "teams('t')/channels('c')/messages('1')"
    assert TeamsConnector.resource_path("users/x/../teams('t')/channels('c')/messages('1')") is None
    assert OutlookConnector.resource_path("Users/u1/Messages/m1") == "users/u1/messages/m1"
    assert OutlookConnector.resource_path("Users/u1/Messages/m1/attachments") is None


# ---- engine: retries, isolation, retention ------------------------------------------------------------------------

class TimeoutConnector(FakeConnector):
    def __init__(self, platform, exc):
        super().__init__(platform)
        self.exc, self.attempts = exc, 0

    def send(self, channel_id, out):
        self.attempts += 1
        raise self.exc


def test_read_timeout_is_not_retried_but_connection_error_is(store, fakes):
    store.create_bridge("b", [(S, "C1", "both"), (W, "R1", "both")])
    fakes[W] = TimeoutConnector(W, requests.ReadTimeout("slow"))
    SyncEngine(store, fakes, sleep=lambda _: None).handle(make_msg(mid="1"))
    assert fakes[W].attempts == 1  # the post may have landed: never duplicate it
    fakes[W] = TimeoutConnector(W, requests.ConnectionError("refused"))
    SyncEngine(store, fakes, sleep=lambda _: None).handle(make_msg(mid="2"))
    assert fakes[W].attempts == 3


def test_one_bad_message_does_not_drop_the_rest(store, fakes, monkeypatch):
    store.create_bridge("b", [(S, "C1", "both"), (W, "R1", "both")])
    engine = SyncEngine(store, fakes, sleep=lambda _: None)
    real = engine.handle

    def flaky(msg):
        if msg.message_id == "bad":
            raise RuntimeError("boom")
        return real(msg)

    monkeypatch.setattr(engine, "handle", flaky)
    app = create_app(store=store, connectors=fakes, agent=None, engine=engine)

    class ListConnector(FakeConnector):
        def is_configured(self):
            return True

        def handle_webhook(self, req):
            from syncbridge.connectors.base import WebhookResult
            return WebhookResult(loaders=[lambda: [make_msg(mid="bad"), make_msg(mid="good")]])

    fakes[S] = ListConnector(S)
    with TestClient(app) as c:
        assert c.post("/webhooks/slack", content=b"{}").status_code == 200
    assert [ch for ch, _ in fakes[W].sent] == ["R1"]  # "good" still delivered


def test_retention_never_wipes_everything(store):
    store.claim_origin(make_msg(mid="keep"))
    assert store.purge_older_than(0) == 0 and store.purge_older_than(-5) == 0
    assert store.claim_origin(make_msg(mid="keep")) is None  # dedup link survived


# ---- Google Chat threads -----------------------------------------------------------------------------------------

def test_google_chat_threads_map_both_ways(store, fakes):
    store.create_bridge("b", [(S, "C1", "both"), (G, "spaces/A", "both")])
    engine = SyncEngine(store, fakes, sleep=lambda _: None)
    root = GoogleChatConnector.parse_event({"type": "MESSAGE", "message": {
        "name": "spaces/A/messages/m1", "text": "root", "space": {"name": "spaces/A"},
        "sender": {"name": "users/1", "type": "HUMAN"}, "thread": {"name": "spaces/A/threads/t1"}}})
    engine.handle(root)
    slack_copy = fakes[S].sent[0]
    reply = GoogleChatConnector.parse_event({"type": "MESSAGE", "message": {
        "name": "spaces/A/messages/m2", "text": "reply", "space": {"name": "spaces/A"}, "threadReply": True,
        "sender": {"name": "users/1", "type": "HUMAN"}, "thread": {"name": "spaces/A/threads/t1"}}})
    engine.handle(reply)
    assert fakes[S].sent[1][1].thread_id == "slack-1"  # Google Chat reply lands in the Slack thread
    assert slack_copy[0] == "C1"
    engine.handle(make_msg(mid="9.0", text="from slack", thread_id="slack-1"))
    assert fakes[G].sent[-1][1].thread_id == "spaces/A/threads/t1"  # Slack reply goes into the Chat thread


# ---- inbound text normalization ----------------------------------------------------------------------------------

def test_slack_markup_is_decoded():
    assert slack_to_plain("a &lt; b &amp; <@U1> in <#C9|eng> see <https://x.io|docs> <!here>") == \
        "a < b & @U1 in #eng see docs (https://x.io) @here"


def test_webex_group_mention_prefix_is_stripped(monkeypatch):
    monkeypatch.setenv("WEBEX_BOT_EMAIL", "bot@webex.bot")
    m = {"id": "1", "roomId": "R", "roomType": "group", "personEmail": "ada@x.com", "text": "SyncBridge !ask hi"}
    assert WebexConnector.parse_message(m, "SyncBridge").text == "!ask hi"
    m["roomType"] = "direct"
    assert WebexConnector.parse_message(m, "SyncBridge").text == "SyncBridge !ask hi"


# ---- misc security -----------------------------------------------------------------------------------------------

def test_remote_agent_url_host_is_parsed(monkeypatch):
    from syncbridge.agents import AgentBridge

    monkeypatch.setenv("AGENTS_ENABLED", "true")
    monkeypatch.setenv("AGENT_BACKEND", "remote")
    monkeypatch.setenv("AGENT_REMOTE_API_KEY", "k")
    for bad in ("http://localhost.evil.com", "http://127.0.0.1.evil.com/x", "ftp://x.com"):
        monkeypatch.setenv("AGENT_REMOTE_URL", bad)
        assert AgentBridge.from_env() is None, bad
    monkeypatch.setenv("AGENT_REMOTE_URL", "http://localhost:9000")
    assert AgentBridge.from_env() is not None


def test_email_tag_value_must_match_when_set(monkeypatch):
    hdr = [{"name": "X-SyncBridge", "value": "1"}]
    assert email_common.has_sync_header(hdr)
    monkeypatch.setenv("SYNCBRIDGE_EMAIL_TAG", "s3cr3t")
    assert not email_common.has_sync_header(hdr)  # outsider's header no longer suppresses their mail
    assert email_common.has_sync_header([{"name": "x-syncbridge", "value": "s3cr3t"}])


def test_jira_issue_key_is_validated(monkeypatch):
    monkeypatch.setattr(jira, "request", lambda *a, **k: pytest.fail("must not call Jira"))
    for bad in ("A-1/../../users/search", "../x", "a b", ""):
        with pytest.raises(ConnectorError):
            jira.jira_get_issue(bad)


# ---- agents, AI loop and MCP -------------------------------------------------------------------------------------

def test_agent_wildcards_do_not_reach_mcp_tools():
    a = agents.Agent("eng", "", None, ("jira_*", "linear__list_*"))
    assert a.allows_tool("jira_get_issue")
    assert not a.allows_tool("jira_cloud__delete_issue")  # MCP server "jira_cloud"
    assert a.allows_tool("linear__list_issues") and not a.allows_tool("linear__delete_issue")


def test_parallel_calls_beyond_budget_are_refused(monkeypatch):
    from google.genai import types
    from test_agents_and_mcp import FakeGemini, text  # reuse helpers

    ran = []
    tools.register_connector("budgetconn", "t", ())
    tools.register_tool(tools.Tool("count_tool", lambda: ran.append(1) or len(ran), "budgetconn", False, "count"))
    try:
        many = types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[
            types.Part(function_call=types.FunctionCall(name="count_tool", args={}, id=f"c{i}")) for i in range(6)]))])
        fake = FakeGemini([many, text("ok")])
        monkeypatch.setattr(gemini_provider, "client", lambda: fake)
        monkeypatch.setenv("MAX_TOOL_CALLS", "2")
        ai.ask([("user", "go")])
        assert len(ran) == 2
        responses = [p.function_response for p in fake.requests[1]["contents"][-1].parts]
        assert sum("budget" in str(r.response) for r in responses) == 4
        assert [r.id for r in responses] == [f"c{i}" for i in range(6)]
    finally:
        tools.unregister_connector("budgetconn")


def test_mcp_timeout_is_enforced():
    t = time.time()
    with pytest.raises((TimeoutError, asyncio.TimeoutError)):
        mcp_client._run(asyncio.sleep(5), timeout=0.3)
    assert time.time() - t < 2


def test_mcp_bad_entries_are_skipped_not_raised():
    assert mcp_client.parse_servers([{"name": "a", "url": 123}, {"name": "b", "url": "https://x.example/m",
                                     "headers_env": ["A"]}, {"name": "c__d", "url": "https://x.example/m"}]) == []


def test_mcp_list_typed_param_and_underscore_param():
    """A tool with ["string","null"] types and a "_meta" param must register and not break the gateway."""
    cfg = mcp_client.ServerConfig(name="odd", url="https://odd.example/mcp", read_only=True)

    class FakeTool:
        name, description, annotations = "weird", "weird tool", None
        input_schema: ClassVar[dict] = {
            "type": "object", "properties": {"q": {"type": ["string", "null"]}, "_meta": {"type": "object"}}}

    try:
        assert mcp_client.register_server(cfg, [FakeTool()]) == ["odd__weird"]
        from esyncbridge_agents.mcp_server import build_server

        build_server()  # must not raise on the "_meta" parameter
    finally:
        tools.unregister_connector("mcp:odd")


def test_failed_mcp_server_is_retried(monkeypatch):
    from test_agents_and_mcp import remote_server

    state = {"up": False}

    def transport(cfg, http_client=None):
        if not state["up"]:
            raise ConnectionError("down")
        return remote_server()

    monkeypatch.setattr(mcp_client, "_transport", transport)
    monkeypatch.setattr(mcp_client, "RETRY_SECONDS", 0)
    monkeypatch.setenv("MCP_SERVERS", json.dumps([{"name": "calc", "url": "https://calc.example/mcp"}]))
    try:
        mcp_client.load(force=True)
        assert not [t for t in tools.all_tools() if t.connector == "mcp:calc"]
        state["up"] = True
        mcp_client.load()  # same config: retried because it failed
        assert "calc__add" in {t.name for t in tools.all_tools()}
    finally:
        tools.unregister_connector("mcp:calc")
        mcp_client.reset()


def test_delivery_error_contract_unchanged():
    assert DeliveryError("x").retryable is True and DeliveryError("x", retryable=False).retryable is False
    assert ChannelRef(S, "C1") == ChannelRef(S, "C1")
