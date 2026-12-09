"""Outlook and Gmail as two-way bridge endpoints (no network)."""
import base64
import email
import json
import time

import pytest

from syncbridge.connectors import email_common
from syncbridge.connectors import gmail as gmail_mod
from syncbridge.connectors import outlook as outlook_mod
from syncbridge.connectors.base import DeliveryError, VerificationError, WebhookRequest
from syncbridge.connectors.gmail import GmailConnector
from syncbridge.connectors.outlook import OutlookConnector
from syncbridge.models import OutboundMessage

OUT = OutboundMessage(text="Deploy finished", author="Ada", source_label="Slack")


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data, self.text = status, data or {}, json.dumps(data or {})

    def json(self):
        return self._data


# ---- shared rules -------------------------------------------------------------------------------------------------

def test_outbound_requires_recipient_allow_list(monkeypatch):
    with pytest.raises(DeliveryError) as e:
        email_common.recipients_for("GMAIL_OUTBOUND_RECIPIENTS", "team@example.com")
    assert e.value.retryable is False
    monkeypatch.setenv("GMAIL_OUTBOUND_RECIPIENTS", json.dumps(
        {"team@example.com": ["a@example.com", "not an email", "b@example.com"]}))
    assert email_common.recipients_for("GMAIL_OUTBOUND_RECIPIENTS", "team@example.com") == [
        "a@example.com", "b@example.com"]
    with pytest.raises(DeliveryError):  # other mailboxes are not covered by that entry
        email_common.recipients_for("GMAIL_OUTBOUND_RECIPIENTS", "other@example.com")


def test_subject_and_body():
    assert email_common.subject_for(OUT) == "[SyncBridge] Ada (Slack)"
    fwd = OutboundMessage(text="", author="Bob", source_label="Outlook", subject="Invoice 42")
    assert email_common.subject_for(fwd) == "[SyncBridge] Invoice 42"
    assert "Deploy finished" in email_common.body_for(OUT)


# ---- Outlook ------------------------------------------------------------------------------------------------------

def test_outlook_send_uses_allow_list_and_sync_header(monkeypatch):
    monkeypatch.setenv("OUTLOOK_OUTBOUND_RECIPIENTS", json.dumps({"mbx1": ["team@example.com"]}))
    monkeypatch.setattr(outlook_mod.msgraph, "app_token", lambda: "tok")
    sent = {}
    monkeypatch.setattr(outlook_mod.requests, "post",
                        lambda url, **kw: sent.update(url=url, **kw) or Resp(202))
    assert OutlookConnector().send("mbx1", OUT) == ""
    msg = sent["json"]["message"]
    assert sent["url"].endswith("/users/mbx1/sendMail")
    assert msg["toRecipients"] == [{"emailAddress": {"address": "team@example.com"}}]
    assert {"name": "X-SyncBridge", "value": "1"} in msg["internetMessageHeaders"]
    assert msg["body"]["contentType"] == "Text"


def test_outlook_ignores_mail_sent_by_syncbridge():
    m = {"id": "E1", "subject": "x", "from": {"emailAddress": {"address": "a@b.c"}},
         "internetMessageHeaders": [{"name": "x-syncbridge", "value": "1"}]}
    assert OutlookConnector.parse_message("Users/u1/Messages/E1", m) is None
    m["internetMessageHeaders"] = [{"name": "Received", "value": "..."}]
    assert OutlookConnector.parse_message("Users/u1/Messages/E1", m) is not None


# ---- Gmail --------------------------------------------------------------------------------------------------------

def push_request(mailbox="team@example.com", token="Bearer t"):
    data = base64.b64encode(json.dumps({"emailAddress": mailbox, "historyId": "99"}).encode()).decode()
    body = json.dumps({"message": {"data": data, "messageId": "1"}, "subscription": "projects/p/subscriptions/s"})
    return WebhookRequest({"authorization": token} if token else {}, {}, body.encode())


@pytest.fixture
def gmail_env(monkeypatch):
    monkeypatch.setenv("GMAIL_PUSH_AUDIENCE", "https://host/sync/webhooks/gmail")
    monkeypatch.setenv("GMAIL_PUSH_SA_EMAIL", "push@proj.iam.gserviceaccount.com")
    monkeypatch.setenv("GMAIL_OAUTH_CLIENT_ID", "id")
    monkeypatch.setenv("GMAIL_OAUTH_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GMAIL_OAUTH_REFRESH_TOKEN", "refresh")


def fake_claims(monkeypatch, email_addr):
    from google.oauth2 import id_token

    monkeypatch.setattr(id_token, "verify_oauth2_token",
                        lambda *a, **k: {"email": email_addr, "email_verified": True})


def test_gmail_push_verification(monkeypatch, gmail_env):
    conn = GmailConnector()
    assert conn.is_configured()
    with pytest.raises(VerificationError):
        conn.handle_webhook(push_request(token=None))
    fake_claims(monkeypatch, "attacker@evil.iam.gserviceaccount.com")
    with pytest.raises(VerificationError):
        conn.handle_webhook(push_request())
    fake_claims(monkeypatch, "push@proj.iam.gserviceaccount.com")
    res = conn.handle_webhook(push_request())
    assert res.status == 200 and len(res.loaders) == 1


def test_gmail_push_loads_recent_inbox_mail(monkeypatch, gmail_env):
    fake_claims(monkeypatch, "push@proj.iam.gserviceaccount.com")
    now_ms = str(int(time.time() * 1000))
    store = {
        "messages": {"messages": [{"id": "m1"}, {"id": "m2"}]},
        "messages/m1": {"id": "m1", "internalDate": now_ms, "snippet": "hello",
                        "payload": {"headers": [{"name": "From", "value": '"Bob Lee" <bob@example.com>'},
                                                {"name": "Subject", "value": "Hi"}]}},
        "messages/m2": {"id": "m2", "internalDate": now_ms,
                        "payload": {"headers": [{"name": "X-SyncBridge", "value": "1"}]}},  # our own mail
    }
    conn = GmailConnector()
    monkeypatch.setattr(conn, "_get", lambda mailbox, path, params=None: store[path])
    msgs = conn.handle_webhook(push_request()).loaders[0]()
    assert len(msgs) == 1
    m = msgs[0]
    assert (m.channel_id, m.message_id, m.sender_name, m.sender_id, m.subject, m.text, m.kind) == (
        "team@example.com", "m1", "Bob Lee", "bob@example.com", "Hi", "", "notification")


def test_gmail_skips_old_mail_and_preview_is_opt_in(monkeypatch):
    now = time.time()
    m = {"id": "m1", "internalDate": str(int((now - 3600) * 1000)), "snippet": "secret",
         "payload": {"headers": [{"name": "From", "value": "bob@example.com"}]}}
    assert GmailConnector.parse_message("team@example.com", m, now=now) is None  # older than 15 minutes
    m["internalDate"] = str(int(now * 1000))
    assert GmailConnector.parse_message("team@example.com", m, now=now).text == ""
    monkeypatch.setenv("GMAIL_INCLUDE_PREVIEW", "true")
    assert GmailConnector.parse_message("team@example.com", m, now=now).text == "secret"


def test_gmail_send_builds_mime_with_sync_header(monkeypatch, gmail_env):
    monkeypatch.setenv("GMAIL_OUTBOUND_RECIPIENTS", json.dumps({"team@example.com": ["ops@example.com"]}))
    conn = GmailConnector()
    monkeypatch.setattr(conn, "_token", lambda mailbox, scope: f"tok:{scope.rsplit('.', 1)[-1]}")
    sent = {}
    monkeypatch.setattr(gmail_mod.requests, "post", lambda url, **kw: sent.update(url=url, **kw) or Resp(200, {"id": "g1"}))
    assert conn.send("team@example.com", OUT) == "g1"
    assert sent["url"].endswith("/team@example.com/messages/send")
    assert sent["headers"]["Authorization"] == "Bearer tok:send"  # send scope only for sending
    mime = email.message_from_bytes(base64.urlsafe_b64decode(sent["json"]["raw"]))
    assert mime["To"] == "ops@example.com" and mime["From"] == "team@example.com"
    assert mime["X-SyncBridge"] == "1" and mime["Subject"] == "[SyncBridge] Ada (Slack)"
    assert "Deploy finished" in mime.get_payload()


def test_outlook_to_gmail_bridge_end_to_end(monkeypatch, store, fakes):
    """An Outlook email is forwarded into a Gmail mailbox and a Slack channel by one bridge."""
    from conftest import FakeConnector  # noqa: F401  (fakes fixture provides instances)

    from syncbridge.engine import SyncEngine
    from syncbridge.models import Platform

    store.create_bridge("mail", [(Platform.OUTLOOK, "mbx1", "send"), (Platform.GMAIL, "team@example.com", "receive"),
                                 (Platform.SLACK, "C1", "receive")])
    msg = OutlookConnector.parse_message("Users/mbx1/Messages/E1", {
        "id": "E1", "subject": "Invoice 42", "from": {"emailAddress": {"name": "Bob", "address": "bob@x.com"}}})
    res = SyncEngine(store, fakes, sleep=lambda _: None).handle(msg)
    assert {d.platform for d in res.delivered} == {Platform.GMAIL, Platform.SLACK}
    out = fakes[Platform.GMAIL].sent[0][1]
    assert out.subject == "Invoice 42" and out.author == "Bob" and out.source_label == "Outlook"
