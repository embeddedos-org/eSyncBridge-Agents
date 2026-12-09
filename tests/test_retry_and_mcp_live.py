"""Durable retry queue, pooled MCP sessions, and live /mcp tool updates."""
import json

import pytest
from conftest import FakeConnector, make_msg
from test_agents_and_mcp import remote_server

from esyncbridge_agents import mcp_client, tools
from syncbridge.engine import RETRY_BASE_DELAY, SyncEngine
from syncbridge.models import ChannelRef, Platform

S, W = Platform.SLACK, Platform.WEBEX


# ---- retry queue -----------------------------------------------------------------------------------------------

def engine(store, fakes, **kw):
    return SyncEngine(store, fakes, sleep=lambda _: None, **kw)


def statuses(store):
    return [d["status"] for d in store.deliveries()]


def test_failed_delivery_is_queued_and_retried_later(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    fakes[W] = FakeConnector(W, fail_times=4)  # 3 immediate attempts fail, then 1 queued retry fails
    eng = engine(store, fakes)
    res = eng.handle(make_msg(text="hello later"))
    assert res.failed and store.retry_count() == 1 and "queued" in statuses(store)

    item = store.due_retries(now=10**12)[0]
    first_due = item["next_attempt_at"]
    assert eng.process_retries(now=first_due - 1) == 0  # not due yet
    assert eng.process_retries(now=first_due) == 0  # 4th failure -> rescheduled with backoff
    again = store.due_retries(now=10**12)[0]
    assert again["attempts"] == item["attempts"] + 1
    assert again["next_attempt_at"] - first_due >= RETRY_BASE_DELAY

    assert eng.process_retries(now=again["next_attempt_at"]) == 1
    assert store.retry_count() == 0
    assert fakes[W].sent[0][1].text == "hello later"
    assert "delivered" in statuses(store)
    assert store.find_linked(make_msg().source, "1.0", ChannelRef(W, "R1")) == "webex-1"  # linked for threads


def test_retry_queue_expiry_and_permanent_errors(store, fakes, monkeypatch):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    monkeypatch.setenv("SYNCBRIDGE_RETRY_HOURS", "1")
    fakes[W] = FakeConnector(W, fail_times=99)
    eng = engine(store, fakes)
    eng.handle(make_msg(mid="1"))
    item = store.due_retries(now=10**12)[0]
    assert eng.process_retries(now=item["expires_at"] + 1) == 0
    assert store.retry_count() == 0 and "expired" in statuses(store)

    eng.handle(make_msg(mid="2"))
    fakes[W].retryable = False
    eng.process_retries(now=store.due_retries(now=10**12)[0]["next_attempt_at"])
    assert store.retry_count() == 0 and "failed" in statuses(store)


def test_retry_queue_can_be_disabled(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    fakes[W] = FakeConnector(W, fail_times=3)
    engine(store, fakes, retry_queue=False).handle(make_msg())
    assert store.retry_count() == 0 and "queued" not in statuses(store)


def test_non_retryable_failures_are_not_queued(store, fakes):
    store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "both")])
    fakes[W] = FakeConnector(W, fail_times=1, retryable=False)
    engine(store, fakes).handle(make_msg())
    assert store.retry_count() == 0


def test_retry_queue_endpoint(monkeypatch, store):
    from conftest import SYNC_API_KEY
    from fastapi.testclient import TestClient

    from syncbridge.app import create_app

    monkeypatch.setenv("SYNCBRIDGE_API_KEYS", SYNC_API_KEY)
    with TestClient(create_app(store=store, connectors={})) as c:
        r = c.get("/v1/retry-queue", headers={"Authorization": f"Bearer {SYNC_API_KEY}"})
        assert r.status_code == 200
        assert c.get("/v1/retry-queue").status_code == 401


# ---- MCP pool and live /mcp ------------------------------------------------------------------------------------

@pytest.fixture
def calc(monkeypatch):
    monkeypatch.setattr(mcp_client, "_transport", lambda cfg, http_client=None: remote_server())
    monkeypatch.setenv("MCP_SERVERS", json.dumps([{"name": "calc", "url": "https://calc.example/mcp"}]))
    yield
    tools.unregister_connector("mcp:calc")
    mcp_client.reset()


def test_pool_reuses_one_session_per_server(calc):
    mcp_client.load(force=True)
    opened = mcp_client.POOL.sessions_opened
    for i in range(5):
        assert str(i + 1) in json.dumps(tools.call("calc__add", {"a": i, "b": 1}))
    assert mcp_client.POOL.sessions_opened == opened + 1


def test_pool_can_be_disabled(calc, monkeypatch):
    monkeypatch.setenv("MCP_POOL", "false")
    mcp_client.load(force=True)
    opened = mcp_client.POOL.sessions_opened
    assert "3" in json.dumps(tools.call("calc__add", {"a": 1, "b": 2}))
    assert mcp_client.POOL.sessions_opened == opened


def mcp_tool_names(client, auth):
    headers = {**auth, "Accept": "application/json, text/event-stream"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    client.post("/mcp", headers=headers, json=init)
    r = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    payload = json.loads(next(line[5:] for line in r.text.splitlines() if line.startswith("data:")))
    return {t["name"] for t in payload["result"]["tools"]}


def test_own_mcp_endpoint_follows_servers_that_appear_later(client, auth, calc):
    assert "calc__add" not in mcp_tool_names(client, auth)  # gateway started before the server was loaded
    mcp_client.load(force=True)
    assert "calc__add" in mcp_tool_names(client, auth)  # no restart needed
    tools.unregister_connector("mcp:calc")
    assert "calc__add" not in mcp_tool_names(client, auth)
