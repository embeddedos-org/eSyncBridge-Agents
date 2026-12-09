import hashlib
import hmac
import json
import time

import pytest

from syncbridge.connectors.base import VerificationError, WebhookRequest
from syncbridge.connectors.google_chat import GoogleChatConnector, gchat_escape
from syncbridge.connectors.outlook import OutlookConnector
from syncbridge.connectors.slack import SlackConnector, slack_escape
from syncbridge.connectors.teams import TeamsConnector
from syncbridge.connectors.webex import WebexConnector
from syncbridge.connectors.zoom import ZoomConnector


def v0_signed(secret, body: bytes, ts=None):
    ts = str(ts or int(time.time()))
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return ts, sig


# ---- Slack ------------------------------------------------------------------------------------------------------

def slack_req(body: dict, secret="s3cret", ts=None, sig=None):
    raw = json.dumps(body).encode()
    t, s = v0_signed(secret, raw, ts)
    return WebhookRequest({"x-slack-request-timestamp": t, "x-slack-signature": sig or s}, {}, raw)


def test_slack_url_verification(monkeypatch):
    monkeypatch.setenv("SYNC_SLACK_SIGNING_SECRET", "s3cret")
    res = SlackConnector().handle_webhook(slack_req({"type": "url_verification", "challenge": "abc"}))
    assert res.body == {"challenge": "abc"}


def test_slack_rejects_bad_and_stale_signatures(monkeypatch):
    monkeypatch.setenv("SYNC_SLACK_SIGNING_SECRET", "s3cret")
    with pytest.raises(VerificationError):
        SlackConnector().handle_webhook(slack_req({"type": "x"}, sig="v0=deadbeef"))
    with pytest.raises(VerificationError):
        SlackConnector().handle_webhook(slack_req({"type": "x"}, ts=int(time.time()) - 3600))
    with pytest.raises(VerificationError):
        SlackConnector().handle_webhook(slack_req({"type": "x"}, secret="wrong"))


def test_slack_parses_user_message_and_skips_bots(monkeypatch):
    monkeypatch.setenv("SYNC_SLACK_SIGNING_SECRET", "s3cret")
    ev = {"type": "message", "channel": "C1", "user": "U1", "text": "hi", "ts": "2.0", "thread_ts": "1.0"}
    res = SlackConnector().handle_webhook(slack_req({"type": "event_callback", "event": ev}))
    msg = res.loaders[0]()
    assert (msg.channel_id, msg.message_id, msg.thread_id, msg.text) == ("C1", "2.0", "1.0", "hi")
    bot = {**ev, "bot_id": "B1"}
    assert SlackConnector().handle_webhook(slack_req({"type": "event_callback", "event": bot})).loaders == []
    edit = {**ev, "subtype": "message_changed"}
    assert SlackConnector().handle_webhook(slack_req({"type": "event_callback", "event": edit})).loaders == []


def test_slack_escape_blocks_broadcast_mentions():
    assert slack_escape("<!channel> & <@U1>") == "&lt;!channel&gt; &amp; &lt;@U1&gt;"


# ---- Webex ------------------------------------------------------------------------------------------------------

def test_webex_signature_and_self_skip(monkeypatch):
    monkeypatch.setenv("WEBEX_WEBHOOK_SECRET", "wsec")
    monkeypatch.setenv("WEBEX_BOT_EMAIL", "bot@webex.bot")
    body = json.dumps({"resource": "messages", "event": "created",
                       "data": {"id": "M1", "personEmail": "ada@example.com"}}).encode()
    sig = hmac.new(b"wsec", body, hashlib.sha1).hexdigest()
    res = WebexConnector().handle_webhook(WebhookRequest({"x-spark-signature": sig}, {}, body))
    assert len(res.loaders) == 1
    own = json.dumps({"resource": "messages", "event": "created",
                      "data": {"id": "M2", "personEmail": "BOT@webex.bot"}}).encode()
    own_sig = hmac.new(b"wsec", own, hashlib.sha1).hexdigest()
    assert WebexConnector().handle_webhook(WebhookRequest({"x-spark-signature": own_sig}, {}, own)).loaders == []
    with pytest.raises(VerificationError):
        WebexConnector().handle_webhook(WebhookRequest({"x-spark-signature": "00"}, {}, body))


# ---- Zoom -------------------------------------------------------------------------------------------------------

def test_zoom_url_validation(monkeypatch):
    monkeypatch.setenv("ZOOM_WEBHOOK_SECRET", "zsec")
    raw = json.dumps({"event": "endpoint.url_validation", "payload": {"plainToken": "pt"}}).encode()
    ts, sig = v0_signed("zsec", raw)
    res = ZoomConnector().handle_webhook(WebhookRequest({"x-zm-request-timestamp": ts, "x-zm-signature": sig}, {}, raw))
    assert res.body == {"plainToken": "pt", "encryptedToken": hmac.new(b"zsec", b"pt", hashlib.sha256).hexdigest()}


# ---- Microsoft Graph (Teams / Outlook) ----------------------------------------------------------------------------

def test_graph_validation_token_handshake(monkeypatch):
    monkeypatch.setenv("TEAMS_CLIENT_STATE", "cs")
    res = TeamsConnector().handle_webhook(WebhookRequest({}, {"validationToken": "tok<1>"}, b""))
    assert res.body == "tok<1>" and res.media_type == "text/plain"


def test_graph_rejects_wrong_client_state(monkeypatch):
    monkeypatch.setenv("TEAMS_CLIENT_STATE", "cs")
    resource = "teams('T')/channels('C')/messages('M')"
    good = json.dumps({"value": [{"clientState": "cs", "resource": resource}]}).encode()
    assert len(TeamsConnector().handle_webhook(WebhookRequest({}, {}, good)).loaders) == 1
    bad = json.dumps({"value": [{"clientState": "nope", "resource": resource}]}).encode()
    with pytest.raises(VerificationError):
        TeamsConnector().handle_webhook(WebhookRequest({}, {}, bad))


def test_teams_parse_reply_and_skip_apps():
    resource = "teams('T')/channels('C')/messages('M')/replies('R')"
    m = {"messageType": "message", "from": {"user": {"id": "u", "displayName": "Ada"}},
         "body": {"contentType": "html", "content": "<p>Hello <b>team</b></p>"}}
    msg = TeamsConnector.parse_message(resource, m)
    assert (msg.channel_id, msg.message_id, msg.thread_id, msg.text) == ("T/C", "R", "M", "Hello team")
    assert TeamsConnector.parse_message(resource, {**m, "from": {"application": {"id": "a"}}}) is None


def test_outlook_hides_body_preview_by_default(monkeypatch):
    m = {"id": "E1", "subject": "Invoice", "bodyPreview": "secret details",
         "from": {"emailAddress": {"name": "Bob", "address": "bob@example.com"}}}
    msg = OutlookConnector.parse_message("Users/u1/Messages/E1", m)
    assert (msg.channel_id, msg.subject, msg.text, msg.kind) == ("u1", "Invoice", "", "notification")
    monkeypatch.setenv("OUTLOOK_INCLUDE_PREVIEW", "true")
    assert OutlookConnector.parse_message("Users/u1/Messages/E1", m).text == "secret details"


# ---- Google Chat ------------------------------------------------------------------------------------------------

def test_google_chat_requires_bearer(monkeypatch):
    monkeypatch.setenv("SYNC_GOOGLE_CHAT_AUDIENCE", "1234")
    with pytest.raises(VerificationError):
        GoogleChatConnector().handle_webhook(WebhookRequest({}, {}, b"{}"))


def test_google_chat_parse_and_escape():
    ev = {"type": "MESSAGE", "message": {"name": "spaces/A/messages/1", "text": "@bot hi", "argumentText": " hi",
                                          "sender": {"name": "users/1", "displayName": "Ada", "type": "HUMAN"},
                                          "space": {"name": "spaces/A"}, "thread": {"name": "spaces/A/threads/t"}}}
    msg = GoogleChatConnector.parse_event(ev)
    assert (msg.channel_id, msg.text, msg.thread_id) == ("spaces/A", "hi", None)
    ev["message"]["sender"]["type"] = "BOT"
    assert GoogleChatConnector.parse_event(ev) is None
    assert "<users/all>" not in gchat_escape("<users/all>")
