"""Slack connector (Events API in, Web API out).

Slack app setup (api.slack.com/apps):
  * Event Subscriptions -> Request URL: https://<host>/webhooks/slack
    Subscribe to bot events: message.channels (and message.groups for private channels).
  * OAuth scopes: channels:history, groups:history, chat:write, users:read.
  * Invite the app to every channel you bridge.

Env: SYNC_SLACK_SIGNING_SECRET, SYNC_SLACK_BOT_TOKEN.
"""
from __future__ import annotations

import hmac
import json
from functools import lru_cache

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from .base import (
    HTTP_TIMEOUT,
    Connector,
    DeliveryError,
    VerificationError,
    WebhookRequest,
    WebhookResult,
    check_timestamp,
    hmac_hex,
    raise_for_response,
    ready,
    truncate,
)

API = "https://slack.com/api"
SYNCED_SUBTYPES = {None, "thread_broadcast", "file_share"}


def slack_escape(text: str) -> str:
    """Escape control characters so bridged text cannot trigger <!channel>, <@user> or link markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackConnector(Connector):
    platform = Platform.SLACK
    required_env = ("SYNC_SLACK_SIGNING_SECRET", "SYNC_SLACK_BOT_TOKEN")

    def verify(self, req: WebhookRequest) -> None:
        ts = req.headers.get("x-slack-request-timestamp")
        check_timestamp(ts)
        expected = "v0=" + hmac_hex(config.env("SYNC_SLACK_SIGNING_SECRET") or "", f"v0:{ts}:".encode() + req.body)
        if not hmac.compare_digest(expected, req.headers.get("x-slack-signature", "")):
            raise VerificationError("bad Slack signature")

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        self.verify(req)
        payload = json.loads(req.body or b"{}")
        if payload.get("type") == "url_verification":
            return WebhookResult(body={"challenge": payload.get("challenge", "")})
        if payload.get("type") != "event_callback":
            return WebhookResult(body={"ok": True})
        msg = self.parse_event(payload.get("event") or {})
        return WebhookResult(body={"ok": True}, loaders=[ready(msg)] if msg else [])

    @staticmethod
    def parse_event(ev: dict) -> CanonicalMessage | None:
        if ev.get("type") != "message" or ev.get("subtype") not in SYNCED_SUBTYPES:
            return None  # edits, deletes, joins, etc. are not synced in v0.1
        if ev.get("bot_id") or ev.get("app_id"):
            return None  # never re-bridge bot posts (including our own)
        ts, thread_ts = ev.get("ts"), ev.get("thread_ts")
        if not ts or not ev.get("channel"):
            return None
        return CanonicalMessage(
            platform=Platform.SLACK,
            channel_id=ev["channel"],
            message_id=ts,
            sender_id=ev.get("user", "unknown"),
            text=ev.get("text", ""),
            thread_id=thread_ts if thread_ts and thread_ts != ts else None,
            timestamp=ts,
            has_attachments=bool(ev.get("files")),
        )

    def display_name(self, msg: CanonicalMessage) -> str:
        return _user_name(msg.sender_id) or msg.sender_id

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        body = {"channel": channel_id, "text": slack_escape(truncate(self.format_text(out))),
                "unfurl_links": False, "unfurl_media": False}
        if out.thread_id:
            body["thread_ts"] = out.thread_id
        resp = requests.post(f"{API}/chat.postMessage", json=body, timeout=HTTP_TIMEOUT,
                             headers={"Authorization": f"Bearer {config.env('SYNC_SLACK_BOT_TOKEN')}"})
        raise_for_response(resp, "Slack chat.postMessage")
        data = resp.json()
        if not data.get("ok"):
            err = data.get("error", "unknown")
            raise DeliveryError(f"Slack error: {err}", retryable=err in ("ratelimited", "internal_error"))
        return data["ts"]


@lru_cache(maxsize=2048)
def _user_name(user_id: str) -> str | None:
    try:
        resp = requests.get(f"{API}/users.info", params={"user": user_id}, timeout=HTTP_TIMEOUT,
                            headers={"Authorization": f"Bearer {config.env('SYNC_SLACK_BOT_TOKEN')}"})
        user = resp.json().get("user") or {}
        profile = user.get("profile") or {}
        return profile.get("display_name") or profile.get("real_name") or user.get("name")
    except (requests.RequestException, ValueError):
        return None
