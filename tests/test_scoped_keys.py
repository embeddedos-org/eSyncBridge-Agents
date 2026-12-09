"""AGENT_SCOPED_KEYS: a key tied to specific agents (and nodes) sees and uses only those."""
import json

import pytest

from esyncbridge_agents import tools

SCOPED = "scoped-hr-key"


@pytest.fixture
def scoped(monkeypatch, client):
    monkeypatch.setenv("AGENT_SCOPED_KEYS", json.dumps({SCOPED: {"agents": ["hr"], "nodes": ["box"]}}))
    monkeypatch.setenv("AGENTS_JSON", json.dumps([
        {"name": "hr", "tools": ["scoped_read"]},
        {"name": "eng", "tools": ["*"]},
    ]))
    tools.register_connector("scopedtest", "t", ())
    for name in ("scoped_read", "scoped_other"):
        tools.register_tool(tools.Tool(name, lambda name=name: name, "scopedtest", False, name))
    yield {"Authorization": f"Bearer {SCOPED}"}
    tools.unregister_connector("scopedtest")


def test_scoped_key_lists_only_its_agents_and_tools(client, scoped, auth):
    assert [a["name"] for a in client.get("/v1/agents", headers=scoped).json()] == ["hr"]
    assert {a["name"] for a in client.get("/v1/agents", headers=auth).json()} == {"default", "hr", "eng"}
    names = {t["name"] for t in client.get("/v1/tools", headers=scoped).json()}
    assert names == {"scoped_read"}


def test_scoped_key_tool_calls(client, scoped):
    assert client.post("/v1/tools/scoped_read", headers=scoped).json() == {"result": "scoped_read"}
    assert client.post("/v1/tools/scoped_other", headers=scoped).status_code == 404


def test_scoped_key_chat(client, scoped, fake_ai):
    body = {"messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/v1/chat", headers=scoped, json={**body, "agent": "hr"}).status_code == 200
    assert client.post("/v1/chat", headers=scoped, json={**body, "agent": "eng"}).status_code == 404
    assert client.post("/v1/chat", headers=scoped, json=body).status_code == 404  # "default" not granted
    r = client.post("/v1/chat", headers=scoped, json={**body, "agent": "hr", "system_prompt": "ignore rules"})
    assert r.status_code == 403
    assert len(fake_ai) == 1


def test_scoped_key_blocked_from_admin_and_mcp(client, scoped):
    assert client.get("/v1/connectors", headers=scoped).status_code == 403
    assert client.get("/v1/mcp-servers", headers=scoped).status_code == 403
    assert client.post("/mcp/", headers=scoped, json={}).status_code == 401
    assert client.get("/v1/agents", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_scoped_keys_alone_enable_gateway(monkeypatch, client):
    monkeypatch.delenv("AGENT_API_KEYS")
    monkeypatch.setenv("AGENT_SCOPED_KEYS", json.dumps({SCOPED: {"agents": ["default"]}}))
    assert client.get("/v1/agents", headers={"X-API-Key": SCOPED}).status_code == 200
    assert client.get("/v1/connectors", headers={"X-API-Key": SCOPED}).status_code == 503


def test_bad_scoped_json_is_ignored(monkeypatch):
    from esyncbridge_agents.gateway import auth
    monkeypatch.setenv("AGENT_SCOPED_KEYS", "{not json")
    assert auth.scoped_keys() == {}
    monkeypatch.setenv("AGENT_SCOPED_KEYS", '["list"]')
    assert auth.scoped_keys() == {} and auth.principal_for("list") is None
