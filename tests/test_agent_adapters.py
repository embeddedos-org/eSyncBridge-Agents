"""Behavioural tests for the agent adapters: Slack bot (Socket Mode), Google Chat and Salesforce webhooks.

slack_bolt's App / SocketModeHandler, Google token verification and the AI core are all faked.
"""
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from google.oauth2 import id_token

from esyncbridge_agents import ai
from esyncbridge_agents.adapters import google_chat, slack_bot
from esyncbridge_agents.connectors import salesforce
from esyncbridge_agents.connectors.http import ConnectorError

# ---- Slack bot ----------------------------------------------------------------------------------------------------


class FakeSlackApp:
    def __init__(self, token):
        self.token = token
        self.handlers = {}
        self.auth_calls = 0
        self.client = SimpleNamespace(auth_test=self._auth_test)

    def _auth_test(self):
        self.auth_calls += 1
        return {"user_id": "UBOT"}

    def event(self, name):
        def decorator(func):
            self.handlers[name] = func
            return func
        return decorator


class FakeSlackClient:
    def __init__(self, replies=None, history=None):
        self.calls = []
        self._replies = replies or []
        self._history = history or []

    def conversations_replies(self, **kw):
        self.calls.append(("replies", kw))
        return {"messages": self._replies}

    def conversations_history(self, **kw):
        self.calls.append(("history", kw))
        return {"messages": self._history}


class Say:
    def __init__(self):
        self.calls = []

    def __call__(self, **kw):
        self.calls.append(kw)


@pytest.fixture
def slack_app(monkeypatch):
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setattr(slack_bot, "App", FakeSlackApp)
    return slack_bot.create_app()


def test_to_turns_roles_mentions_and_history_limit(monkeypatch):
    monkeypatch.setattr(slack_bot, "HISTORY_LIMIT", 3)
    msgs = [
        {"user": "U1", "text": "dropped by the history limit"},
        {"user": "U1", "text": "<@UBOT> what is up?"},
        {"user": "UBOT", "text": "my earlier reply"},
        {"bot_id": "B9", "user": "U7", "text": "another bot"},
    ]
    assert slack_bot.to_turns(msgs, "UBOT") == [
        ("user", " what is up?"), ("model", "my earlier reply"), ("model", "another bot"),
    ]
    assert slack_bot.to_turns([{"user": "U1"}], "UBOT") == [("user", "")]  # missing text tolerated


def test_create_app_uses_bot_token_and_registers_handlers(slack_app):
    assert slack_app.token == "xoxb-fake"
    assert slack_app.auth_calls == 1  # bot user id looked up once at startup, not per message
    assert set(slack_app.handlers) == {"app_mention", "message"}


def test_top_level_mention_is_answered_in_a_new_thread(slack_app, fake_ai):
    client, say = FakeSlackClient(), Say()
    event = {"channel": "C1", "ts": "111.1", "user": "U1", "text": "<@UBOT> **status** of ABC-1?"}
    slack_app.handlers["app_mention"](event=event, client=client, say=say, logger=logging.getLogger("t"))
    assert client.calls == []  # no history fetch for a top-level mention
    assert fake_ai[0]["turns"] == [("user", " **status** of ABC-1?")]
    assert fake_ai[0]["system_prompt"].endswith(slack_bot.SLACK_FORMAT)
    assert say.calls == [{"text": "fake answer", "thread_ts": "111.1"}]


def test_mention_inside_thread_uses_thread_history(slack_app, fake_ai):
    replies = [{"user": "U1", "text": "root"}, {"user": "UBOT", "text": "bot said"}, {"user": "U2", "text": "<@UBOT> and?"}]
    client, say = FakeSlackClient(replies=replies), Say()
    event = {"channel": "C1", "ts": "222.2", "thread_ts": "200.0", "user": "U2", "text": "<@UBOT> and?"}
    slack_app.handlers["app_mention"](event=event, client=client, say=say, logger=logging.getLogger("t"))
    assert client.calls == [("replies", {"channel": "C1", "ts": "200.0"})]
    assert fake_ai[0]["turns"] == [("user", "root"), ("model", "bot said"), ("user", " and?")]
    assert say.calls[0]["thread_ts"] == "200.0"  # reply stays in the existing thread


def test_answer_markdown_bold_is_converted_to_mrkdwn(slack_app, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda *a, **k: "**Done** and **shipped**")
    say = Say()
    slack_app.handlers["app_mention"](event={"channel": "C", "ts": "1"}, client=FakeSlackClient(), say=say,
                                      logger=logging.getLogger("t"))
    assert say.calls == [{"text": "*Done* and *shipped*", "thread_ts": "1"}]


def test_ai_failure_posts_apology_and_logs(slack_app, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(ai, "ask", boom)
    logged = []
    logger = SimpleNamespace(exception=lambda msg: logged.append(msg))
    say = Say()
    slack_app.handlers["app_mention"](event={"channel": "C", "ts": "1", "text": "hi"}, client=FakeSlackClient(),
                                      say=say, logger=logger)
    assert say.calls == [{"text": "Sorry, I hit an error. Please try again.", "thread_ts": "1"}]
    assert logged == ["AI call failed"]


def test_empty_ai_answer_posts_nothing(slack_app, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda *a, **k: "")
    say = Say()
    slack_app.handlers["app_mention"](event={"channel": "C", "ts": "1"}, client=FakeSlackClient(), say=say,
                                      logger=logging.getLogger("t"))
    assert say.calls == []


@pytest.mark.parametrize("event", [
    {"channel": "C1", "channel_type": "channel", "user": "U1", "text": "public chatter"},
    {"channel": "D1", "channel_type": "im", "bot_id": "B1", "text": "a bot (or ourselves)"},
    {"channel": "D1", "channel_type": "im", "subtype": "message_changed", "text": "edit"},
    {"channel": "D1", "channel_type": "mpim", "user": "U1", "text": "group dm"},
])
def test_message_handler_ignores_non_dm_bot_and_subtype_events(slack_app, fake_ai, event):
    client, say = FakeSlackClient(), Say()
    slack_app.handlers["message"](event=event, client=client, say=say, logger=logging.getLogger("t"))
    assert fake_ai == [] and say.calls == [] and client.calls == []


def test_dm_uses_channel_history_oldest_first_and_replies_inline(slack_app, fake_ai):
    history = [{"user": "U1", "text": "newest"}, {"user": "UBOT", "text": "middle"}, {"user": "U1", "text": "oldest"}]
    client, say = FakeSlackClient(history=history), Say()
    event = {"channel": "D1", "channel_type": "im", "user": "U1", "ts": "5.0", "text": "newest"}
    slack_app.handlers["message"](event=event, client=client, say=say, logger=logging.getLogger("t"))
    assert client.calls == [("history", {"channel": "D1", "limit": slack_bot.HISTORY_LIMIT})]
    assert fake_ai[0]["turns"] == [("user", "oldest"), ("model", "middle"), ("user", "newest")]
    assert say.calls == [{"text": "fake answer", "thread_ts": None}]  # top-level DM answer, not threaded


def test_dm_in_thread_uses_thread_replies(slack_app, fake_ai):
    client, say = FakeSlackClient(replies=[{"user": "U1", "text": "q"}]), Say()
    event = {"channel": "D1", "channel_type": "im", "user": "U1", "ts": "6.0", "thread_ts": "4.0", "text": "q"}
    slack_app.handlers["message"](event=event, client=client, say=say, logger=logging.getLogger("t"))
    assert client.calls == [("replies", {"channel": "D1", "ts": "4.0"})]
    assert say.calls == [{"text": "fake answer", "thread_ts": "4.0"}]


def test_main_starts_socket_mode_with_app_token(monkeypatch):
    started = []

    class FakeHandler:
        def __init__(self, app, app_token):
            self.app, self.app_token = app, app_token

        def start(self):
            started.append(self)

    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-fake")
    monkeypatch.setattr(slack_bot, "App", FakeSlackApp)
    monkeypatch.setattr(slack_bot, "SocketModeHandler", FakeHandler)
    slack_bot.main()
    assert len(started) == 1
    assert started[0].app_token == "xapp-fake"
    assert isinstance(started[0].app, FakeSlackApp) and started[0].app.token == "xoxb-fake"


# ---- Google Chat --------------------------------------------------------------------------------------------------

@pytest.fixture
def chat_project(monkeypatch):
    """Project-number audience with a token verifier that accepts 'good' and records its arguments."""
    monkeypatch.setenv("GOOGLE_CHAT_AUDIENCE", "123456789")
    seen = []

    def verify_token(token, request, audience=None, certs_url=None, **kw):
        seen.append({"token": token, "audience": audience, "certs_url": certs_url})
        if token != "good":
            raise ValueError("Token expired")
        return {"iss": google_chat.CHAT_ISSUER, "aud": audience}

    monkeypatch.setattr(id_token, "verify_token", verify_token)
    return seen


GOOD = {"Authorization": "Bearer good"}


def test_google_chat_message_is_answered(client, chat_project, fake_ai):
    r = client.post("/webhooks/google-chat", headers=GOOD,
                    json={"type": "MESSAGE", "message": {"text": "@Bot hi", "argumentText": " hi"}})
    assert r.status_code == 200 and r.json() == {"text": "fake answer"}
    assert chat_project == [{"token": "good", "audience": "123456789", "certs_url": google_chat.CHAT_CERTS}]
    assert fake_ai[0]["turns"] == [("user", " hi")]  # argumentText (mention stripped) preferred over text
    assert fake_ai[0]["system_prompt"].endswith("You are replying in Google Chat.")


def test_google_chat_addon_format_gets_addon_response(client, chat_project, fake_ai):
    event = {"chat": {"messagePayload": {"message": {"text": "status?"}}}}
    r = client.post("/webhooks/google-chat", headers=GOOD, json=event)
    assert r.json() == {"hostAppDataAction": {"chatDataAction": {"createMessageAction": {
        "message": {"text": "fake answer"}}}}}
    assert fake_ai[0]["turns"] == [("user", "status?")]


def test_google_chat_added_to_space_greets_without_ai(client, chat_project, fake_ai, monkeypatch):
    monkeypatch.setenv("AGENT_NAME", "Helper")
    r = client.post("/webhooks/google-chat", headers=GOOD, json={"type": "ADDED_TO_SPACE", "space": {}})
    assert r.status_code == 200
    assert r.json()["text"].startswith("Hi! I'm Helper.")
    assert fake_ai == []


@pytest.mark.parametrize("event", [
    {"type": "REMOVED_FROM_SPACE"},
    {"type": "MESSAGE", "message": {}},
    {"type": "MESSAGE"},
    {"chat": {"messagePayload": None}},
    {"chat": {}},
])
def test_google_chat_events_without_text_return_empty(client, chat_project, fake_ai, event):
    r = client.post("/webhooks/google-chat", headers=GOOD, json=event)
    assert r.status_code == 200 and r.json() == {}
    assert fake_ai == []


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Basic Zm9vOmJhcg=="}, {"Authorization": "Bearer"}])
def test_google_chat_missing_bearer_is_401_without_verifying(client, chat_project, headers):
    r = client.post("/webhooks/google-chat", headers=headers, json={"type": "MESSAGE"})
    assert r.status_code == 401
    assert chat_project == []  # never reached Google's verifier


def test_google_chat_expired_token_is_401(client, chat_project, fake_ai):
    r = client.post("/webhooks/google-chat", headers={"Authorization": "Bearer stale"},
                    json={"type": "MESSAGE", "message": {"text": "hi"}})
    assert r.status_code == 401 and fake_ai == []


def test_google_chat_wrong_issuer_is_401(client, monkeypatch, fake_ai):
    monkeypatch.setenv("GOOGLE_CHAT_AUDIENCE", "123456789")
    monkeypatch.setattr(id_token, "verify_token", lambda *a, **k: {"iss": "someone@else.iam.gserviceaccount.com"})
    r = client.post("/webhooks/google-chat", headers=GOOD, json={"type": "MESSAGE", "message": {"text": "hi"}})
    assert r.status_code == 401 and fake_ai == []


def test_google_chat_url_audience_checks_verified_email(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setenv("GOOGLE_CHAT_AUDIENCE", "https://gw.example/webhooks/google-chat")
    seen = []

    def verify_oauth2_token(token, request, audience=None, **kw):
        seen.append((token, audience))
        return claims

    monkeypatch.setattr(id_token, "verify_oauth2_token", verify_oauth2_token)
    claims = {"email": google_chat.CHAT_ISSUER, "email_verified": False}
    with pytest.raises(HTTPException) as e:
        google_chat.verify_google_token("bearer  tok ")  # case-insensitive scheme, token whitespace stripped
    assert e.value.status_code == 401
    assert seen == [("tok", "https://gw.example/webhooks/google-chat")]

    claims = {"email": google_chat.CHAT_ISSUER}  # email_verified missing -> rejected
    with pytest.raises(HTTPException):
        google_chat.verify_google_token("Bearer tok")

    monkeypatch.setenv("GOOGLE_CHAT_TOKEN_EMAIL", "addons@gcp-sa.iam.gserviceaccount.com")
    claims = {"email": google_chat.CHAT_ISSUER, "email_verified": True}
    with pytest.raises(HTTPException):  # default signer no longer accepted once an explicit one is configured
        google_chat.verify_google_token("Bearer tok")
    claims = {"email": "addons@gcp-sa.iam.gserviceaccount.com", "email_verified": True}
    google_chat.verify_google_token("Bearer tok")


@pytest.mark.parametrize("body,ctype", [(b"{not json", "application/json"), (b"[1, 2]", "application/json"),
                                        (b'"text"', "application/json")])
def test_google_chat_malformed_payload_is_400(client, chat_project, fake_ai, body, ctype):
    r = client.post("/webhooks/google-chat", headers={**GOOD, "Content-Type": ctype}, content=body)
    assert r.status_code == 400 and r.json()["detail"] == "Malformed payload"
    assert fake_ai == []


def test_google_chat_bad_token_rejected_before_body_is_parsed(client, chat_project):
    r = client.post("/webhooks/google-chat", headers={"Authorization": "Bearer nope",
                                                      "Content-Type": "application/json"}, content=b"{garbage")
    assert r.status_code == 401  # auth first: unauthenticated junk never gets a parse-error oracle


def test_google_chat_ai_failure_returns_apology(client, chat_project, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("quota")

    monkeypatch.setattr(ai, "ask", boom)
    r = client.post("/webhooks/google-chat", headers=GOOD, json={"type": "MESSAGE", "message": {"text": "hi"}})
    assert r.status_code == 200 and r.json() == {"text": "Sorry, I hit an error. Please try again."}


def test_google_chat_none_answer_becomes_empty_text(client, chat_project, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    r = client.post("/webhooks/google-chat", headers=GOOD, json={"type": "MESSAGE", "message": {"text": "hi"}})
    assert r.json() == {"text": ""}


# ---- Salesforce webhook -------------------------------------------------------------------------------------------

SF_SECRET = {"X-Webhook-Secret": "s3cret"}


@pytest.fixture
def sf_secret(monkeypatch):
    monkeypatch.setenv("SALESFORCE_WEBHOOK_SECRET", "s3cret")


@pytest.fixture
def sf_configured(monkeypatch, sf_secret):
    for k in ("SF_INSTANCE_URL", "SF_CLIENT_ID", "SF_CLIENT_SECRET"):
        monkeypatch.setenv(k, "x")


def test_salesforce_webhook_includes_record_in_prompt(client, sf_configured, fake_ai, monkeypatch):
    fetched = []

    def get_record(object_name, record_id):
        fetched.append((object_name, record_id))
        return {"Id": record_id, "StageName": "Negotiation"}

    monkeypatch.setattr(salesforce, "salesforce_get_record", get_record)
    r = client.post("/webhooks/salesforce", headers=SF_SECRET, json={
        "question": "Summarize next steps", "object_name": "Opportunity", "record_id": "0065g00000ABCDE"})
    assert r.status_code == 200 and r.json() == {"answer": "fake answer"}
    assert fetched == [("Opportunity", "0065g00000ABCDE")]
    (role, prompt), = fake_ai[0]["turns"]
    assert role == "user"
    assert prompt.startswith("Summarize next steps\n\nSalesforce Opportunity record:\n")
    assert "Negotiation" in prompt
    assert fake_ai[0]["use_tools"] is False  # webhook answers never trigger tool calls


def test_salesforce_webhook_record_requested_but_connector_unconfigured_is_503(client, sf_secret, fake_ai,
                                                                               monkeypatch):
    monkeypatch.setattr(salesforce, "salesforce_get_record", lambda *a: pytest.fail("must not fetch"))
    r = client.post("/webhooks/salesforce", headers=SF_SECRET, json={
        "question": "q", "object_name": "Account", "record_id": "001000000000001"})
    assert r.status_code == 503 and "not configured" in r.json()["detail"]
    assert fake_ai == []


def test_salesforce_webhook_partial_record_ref_is_just_a_question(client, sf_secret, fake_ai, monkeypatch):
    monkeypatch.setattr(salesforce, "salesforce_get_record", lambda *a: pytest.fail("must not fetch"))
    r = client.post("/webhooks/salesforce", headers=SF_SECRET, json={"question": "q", "object_name": "Account"})
    assert r.status_code == 200
    assert fake_ai[0]["turns"] == [("user", "q")]


def test_salesforce_webhook_none_answer_is_empty_string(client, sf_secret, monkeypatch):
    monkeypatch.setattr(ai, "ask", lambda *a, **k: None)
    r = client.post("/webhooks/salesforce", headers=SF_SECRET, json={"question": "q"})
    assert r.json() == {"answer": ""}


def test_salesforce_webhook_secret_checks(client, monkeypatch, fake_ai):
    assert client.post("/webhooks/salesforce", headers=SF_SECRET, json={"question": "q"}).status_code == 503
    monkeypatch.setenv("SALESFORCE_WEBHOOK_SECRET", "s3cret")
    assert client.post("/webhooks/salesforce", json={"question": "q"}).status_code == 401
    assert client.post("/webhooks/salesforce", headers={"X-Webhook-Secret": "wrong"},
                       json={"question": "q"}).status_code == 401
    assert fake_ai == []


def test_salesforce_webhook_requires_question(client, sf_secret, fake_ai):
    r = client.post("/webhooks/salesforce", headers=SF_SECRET, json={"object_name": "Account"})
    assert r.status_code == 422 and fake_ai == []


def test_salesforce_webhook_bad_record_id_is_not_a_500(monkeypatch, sf_configured, fake_ai):
    monkeypatch.setenv("AGENT_API_KEYS", "k")
    from esyncbridge_agents.gateway.app import create_app

    def get_record(object_name, record_id):
        raise ConnectorError("Invalid object name or record id")

    monkeypatch.setattr(salesforce, "salesforce_get_record", get_record)
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        r = c.post("/webhooks/salesforce", headers=SF_SECRET, json={
            "question": "q", "object_name": "Account", "record_id": "not-an-id"})
    assert r.status_code in (400, 422, 502)
