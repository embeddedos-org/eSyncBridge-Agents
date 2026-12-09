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
    assert "ask_agent" in r.text and "ask_eos_agent" in r.text  # new name + legacy alias


def test_jira_webhook_rejects_bad_secret(client, monkeypatch):
    monkeypatch.setenv("JIRA_WEBHOOK_SECRET", "s3cret")
    r = client.post("/webhooks/jira", headers={"X-Webhook-Secret": "nope"}, json={"issue_key": "ABC-1"})
    assert r.status_code == 401


def test_jira_webhook_comments_back(client, monkeypatch, fake_ai):
    from esyncbridge_agents.connectors import jira

    for k, v in {"JIRA_WEBHOOK_SECRET": "s3cret", "JIRA_BASE_URL": "https://x.atlassian.net",
                 "JIRA_EMAIL": "a@b.c", "JIRA_API_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)
    posted = {}
    monkeypatch.setattr(jira, "jira_get_issue", lambda key: {"key": key, "summary": "Bug"})
    monkeypatch.setattr(jira, "jira_add_comment", lambda key, text: posted.update(key=key, text=text))
    r = client.post("/webhooks/jira", headers={"X-Webhook-Secret": "s3cret"},
                    json={"issue_key": "ABC-1", "action": "triage"})
    assert r.status_code == 200 and r.json()["commented"] is True
    assert posted["key"] == "ABC-1" and "fake answer" in posted["text"]
    assert posted["text"].startswith("[eSyncBridge Agent - triage]")


def test_jira_webhook_unknown_issue_is_502_not_500(client, monkeypatch, fake_ai):
    from esyncbridge_agents.connectors import jira
    from esyncbridge_agents.connectors.http import ConnectorError

    for k, v in {"JIRA_WEBHOOK_SECRET": "s3cret", "JIRA_BASE_URL": "https://x.atlassian.net",
                 "JIRA_EMAIL": "a@b.c", "JIRA_API_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)

    def missing(key):
        raise ConnectorError("Jira 404: Issue does not exist")

    monkeypatch.setattr(jira, "jira_get_issue", missing)
    r = client.post("/webhooks/jira", headers={"X-Webhook-Secret": "s3cret"}, json={"issue_key": "ABC-404"})
    assert r.status_code == 502 and "Issue does not exist" in r.json()["detail"]
    assert fake_ai == []  # no AI call for an issue we could not load


def test_salesforce_webhook(client, monkeypatch, fake_ai):
    monkeypatch.setenv("SALESFORCE_WEBHOOK_SECRET", "s3cret")
    r = client.post("/webhooks/salesforce", headers={"X-Webhook-Secret": "s3cret"},
                    json={"question": "What next?"})
    assert r.status_code == 200 and r.json() == {"answer": "fake answer"}
    legacy = client.post("/webhooks/salesforce", headers={"X-EoS-Webhook-Secret": "s3cret"},
                         json={"question": "What next?"})
    assert legacy.status_code == 200  # header from before the rename still accepted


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


def test_legacy_api_key_env_still_works(monkeypatch):
    from esyncbridge_agents import config

    monkeypatch.delenv("AGENT_API_KEYS", raising=False)
    monkeypatch.setenv("EOS_API_KEYS", "old-key")
    assert config.api_keys() == ["old-key"]
    monkeypatch.setenv("AGENT_API_KEYS", "new-key")
    assert config.api_keys() == ["new-key"]


def test_system_prompt_is_generic_and_brandable(monkeypatch):
    from esyncbridge_agents import config

    assert "your organization" in config.system_prompt()
    monkeypatch.setenv("ORG_NAME", "Example Corp")
    monkeypatch.setenv("AGENT_NAME", "Helper")
    assert config.system_prompt().startswith("You are Helper, the AI assistant for Example Corp.")


def test_google_chat_url_audience_requires_exact_signer(monkeypatch):
    """A Google-signed token from some other service account must be rejected."""
    import pytest
    from fastapi import HTTPException
    from google.oauth2 import id_token

    from esyncbridge_agents.adapters import google_chat

    monkeypatch.setenv("GOOGLE_CHAT_AUDIENCE", "https://gw.example/webhooks/google-chat")
    claims = {"email": "attacker@evil-project.iam.gserviceaccount.com", "email_verified": True}
    monkeypatch.setattr(id_token, "verify_oauth2_token", lambda *a, **k: claims)
    with pytest.raises(HTTPException) as e:
        google_chat.verify_google_token("Bearer t")
    assert e.value.status_code == 401
    claims["email"] = google_chat.CHAT_ISSUER
    google_chat.verify_google_token("Bearer t")  # exact Chat signer passes
