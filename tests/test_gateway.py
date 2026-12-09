def test_health_is_public(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_api_requires_key(client):
    assert client.get("/v1/tools").status_code == 401
    assert client.get("/v1/tools", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_x_api_key_header_works(client):
    assert client.get("/v1/tools", headers={"X-API-Key": "test-key-123"}).status_code == 200


def test_connectors_listed(client, auth):
    r = client.get("/v1/connectors", headers=auth)
    assert r.status_code == 200
    assert {c["name"] for c in r.json()} >= {"jira", "salesforce", "github"}


def test_unavailable_tool_is_404(client, auth):
    assert client.post("/v1/tools/jira_search", headers=auth, json={"jql": "x"}).status_code == 404


def test_chat_uses_ai_core(client, auth, fake_ai):
    r = client.post("/v1/chat", headers=auth, json={"messages": [{"role": "user", "content": "hello"}]})
    assert r.status_code == 200
    assert r.json()["reply"] == "fake answer"
    assert fake_ai[0]["turns"] == [("user", "hello")]


def test_mcp_requires_key(client):
    r = client.post("/mcp", json={})
    assert r.status_code == 401


def test_mcp_lists_tools(client, auth):
    headers = {**auth, "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    init = {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "test", "version": "0"}},
    }
    r = client.post("/mcp", headers=headers, json=init)
    assert r.status_code == 200, r.text
    r = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert r.status_code == 200, r.text
    assert "ask_eos_agent" in r.text


def test_jira_webhook_rejects_bad_secret(client, monkeypatch):
    monkeypatch.setenv("JIRA_WEBHOOK_SECRET", "s3cret")
    r = client.post("/webhooks/jira", headers={"X-EoS-Webhook-Secret": "nope"}, json={"issue_key": "EOS-1"})
    assert r.status_code == 401


def test_jira_webhook_comments_back(client, monkeypatch, fake_ai):
    from esyncbridge_agents.connectors import jira

    for k, v in {"JIRA_WEBHOOK_SECRET": "s3cret", "JIRA_BASE_URL": "https://x.atlassian.net",
                 "JIRA_EMAIL": "a@b.c", "JIRA_API_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)
    posted = {}
    monkeypatch.setattr(jira, "jira_get_issue", lambda key: {"key": key, "summary": "Bug"})
    monkeypatch.setattr(jira, "jira_add_comment", lambda key, text: posted.update(key=key, text=text))
    r = client.post("/webhooks/jira", headers={"X-EoS-Webhook-Secret": "s3cret"},
                    json={"issue_key": "EOS-1", "action": "triage"})
    assert r.status_code == 200 and r.json()["commented"] is True
    assert posted["key"] == "EOS-1" and "fake answer" in posted["text"]


def test_salesforce_webhook(client, monkeypatch, fake_ai):
    monkeypatch.setenv("SALESFORCE_WEBHOOK_SECRET", "s3cret")
    r = client.post("/webhooks/salesforce", headers={"X-EoS-Webhook-Secret": "s3cret"},
                    json={"question": "What next?"})
    assert r.status_code == 200 and r.json() == {"answer": "fake answer"}


def test_google_chat_requires_audience(client):
    r = client.post("/webhooks/google-chat", json={"type": "MESSAGE"})
    assert r.status_code == 503


def test_google_chat_rejects_bad_token(client, monkeypatch):
    monkeypatch.setenv("GOOGLE_CHAT_AUDIENCE", "123456")
    r = client.post("/webhooks/google-chat", headers={"Authorization": "Bearer bad"}, json={"type": "MESSAGE"})
    assert r.status_code == 401


def test_google_chat_formats():
    from esyncbridge_agents.adapters.google_chat import build_response, extract_text

    assert extract_text({"type": "MESSAGE", "message": {"argumentText": " hi"}}) == (" hi", False)
    addon = {"chat": {"messagePayload": {"message": {"text": "yo"}}}}
    assert extract_text(addon) == ("yo", True)
    assert "hostAppDataAction" in build_response("x", True)
