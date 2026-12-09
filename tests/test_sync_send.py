"""Outbound request shape and error mapping for each chat connector (requests is mocked; no network)."""
import json

import pytest

from syncbridge.connectors import google_chat as gchat_mod
from syncbridge.connectors import slack as slack_mod
from syncbridge.connectors import teams as teams_mod
from syncbridge.connectors import webex as webex_mod
from syncbridge.connectors import zoom as zoom_mod
from syncbridge.connectors.base import DeliveryError
from syncbridge.models import OutboundMessage

OUT = OutboundMessage(text="ship <!channel> & go", author="Ada", source_label="Teams", thread_id="T1")


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data, self.text = status, data if data is not None else {}, json.dumps(data or {})

    def json(self):
        return self._data


def capture(monkeypatch, module, resp):
    sent = {}
    monkeypatch.setattr(module.requests, "post", lambda url, **kw: sent.update(url=url, **kw) or resp)
    return sent


def test_slack_send_escapes_and_threads(monkeypatch):
    monkeypatch.setenv("SYNC_SLACK_BOT_TOKEN", "xoxb")
    sent = capture(monkeypatch, slack_mod, Resp(200, {"ok": True, "ts": "9.9"}))
    assert slack_mod.SlackConnector().send("C1", OUT) == "9.9"
    body = sent["json"]
    assert body["channel"] == "C1" and body["thread_ts"] == "T1" and body["unfurl_links"] is False
    assert "&lt;!channel&gt;" in body["text"] and "&amp;" in body["text"]  # no @channel broadcast


@pytest.mark.parametrize("error,retryable", [("ratelimited", True), ("channel_not_found", False)])
def test_slack_api_errors_map_to_retryable(monkeypatch, error, retryable):
    monkeypatch.setenv("SYNC_SLACK_BOT_TOKEN", "xoxb")
    capture(monkeypatch, slack_mod, Resp(200, {"ok": False, "error": error}))
    with pytest.raises(DeliveryError) as e:
        slack_mod.SlackConnector().send("C1", OUT)
    assert e.value.retryable is retryable


@pytest.mark.parametrize("status,retryable", [(429, True), (503, True), (403, False)])
def test_http_status_maps_to_retryable(monkeypatch, status, retryable):
    monkeypatch.setenv("WEBEX_BOT_TOKEN", "t")
    capture(monkeypatch, webex_mod, Resp(status))
    with pytest.raises(DeliveryError) as e:
        webex_mod.WebexConnector().send("R1", OUT)
    assert e.value.retryable is retryable


def test_webex_send_plain_text_with_parent(monkeypatch):
    monkeypatch.setenv("WEBEX_BOT_TOKEN", "t")
    sent = capture(monkeypatch, webex_mod, Resp(200, {"id": "W1"}))
    assert webex_mod.WebexConnector().send("R1", OUT) == "W1"
    assert sent["json"]["roomId"] == "R1" and sent["json"]["parentId"] == "T1" and "markdown" not in sent["json"]


def test_teams_send_needs_configured_webhook(monkeypatch):
    with pytest.raises(DeliveryError) as e:
        teams_mod.TeamsConnector().send("T/C", OUT)
    assert e.value.retryable is False
    monkeypatch.setenv("TEAMS_OUTBOUND_WEBHOOKS", json.dumps({"T/C": "https://flow.example/hook"}))
    sent = capture(monkeypatch, teams_mod, Resp(202))
    assert teams_mod.TeamsConnector().send("T/C", OUT) == ""
    card = sent["json"]["attachments"][0]["content"]
    assert sent["url"] == "https://flow.example/hook" and card["type"] == "AdaptiveCard"
    assert card["body"][0]["text"] == "Ada (Teams)"


def test_google_chat_send_threads_by_name_and_links_thread(monkeypatch):
    conn = gchat_mod.GoogleChatConnector()
    monkeypatch.setattr(conn, "_token", lambda: "tok")
    sent = capture(monkeypatch, gchat_mod, Resp(200, {"name": "spaces/A/messages/m9",
                                                     "thread": {"name": "spaces/A/threads/t9"}}))
    threaded = OutboundMessage(text="<users/all> hi", author="Ada", source_label="Slack",
                               thread_id="spaces/A/threads/t1")
    assert conn.send("spaces/A", threaded) == "spaces/A/threads/t9"
    assert sent["json"]["thread"] == {"name": "spaces/A/threads/t1"}
    assert sent["params"]["messageReplyOption"] == "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
    assert "<users/all>" not in sent["json"]["text"]
    # a message name is not a thread name: post top-level instead of sending an invalid thread
    conn.send("spaces/A", OutboundMessage(text="x", author="A", source_label="S", thread_id="spaces/A/messages/m1"))
    assert "thread" not in sent["json"]


def test_zoom_send_uses_chatbot_api(monkeypatch):
    for k, v in {"ZOOM_BOT_JID": "bot@xmpp.zoom.us", "ZOOM_ACCOUNT_ID": "acc"}.items():
        monkeypatch.setenv(k, v)
    conn = zoom_mod.ZoomConnector()
    monkeypatch.setattr(conn, "_access_token", lambda: "tok")
    sent = capture(monkeypatch, zoom_mod, Resp(200, {"message_id": "z1"}))
    assert conn.send("chan@conference.xmpp.zoom.us", OUT) == "z1"
    body = sent["json"]
    assert body["robot_jid"] == "bot@xmpp.zoom.us" and body["to_jid"] == "chan@conference.xmpp.zoom.us"
    assert body["content"]["head"]["text"] == "Ada (Teams)"
