"""Zoom Team Chat connector (EXPERIMENTAL: validate payload fields against your Zoom app before relying on it).

Zoom App Marketplace -> General app (or Team Chat app):
  * Event subscription endpoint: https://<host>/webhooks/zoom ; secret token -> ZOOM_WEBHOOK_SECRET
    Subscribe to the Team Chat "chat message sent" event.
  * Chatbot credentials for posting: ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET, ZOOM_BOT_JID, ZOOM_ACCOUNT_ID.

Bridge channel id for Zoom: the channel JID used by the chatbot API (to_jid).

Env: ZOOM_WEBHOOK_SECRET, ZOOM_CLIENT_ID, ZOOM_CLIENT_SECRET, ZOOM_BOT_JID, ZOOM_ACCOUNT_ID.
"""
from __future__ import annotations

import base64
import json
import threading
import time
from typing import Any

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from .base import (
    HTTP_TIMEOUT,
    Connector,
    VerificationError,
    WebhookRequest,
    WebhookResult,
    check_timestamp,
    hmac_hex,
    raise_for_response,
    ready,
    safe_equals,
    truncate,
)

API = "https://api.zoom.us/v2"


class ZoomConnector(Connector):
    platform = Platform.ZOOM
    required_env = ("ZOOM_WEBHOOK_SECRET", "ZOOM_CLIENT_ID", "ZOOM_CLIENT_SECRET", "ZOOM_BOT_JID", "ZOOM_ACCOUNT_ID")

    def __init__(self):
        self._lock = threading.Lock()
        self._token: tuple[str, float] | None = None

    def verify(self, req: WebhookRequest) -> None:
        ts = req.headers.get("x-zm-request-timestamp")
        check_timestamp(ts)
        expected = "v0=" + hmac_hex(config.env("ZOOM_WEBHOOK_SECRET") or "", f"v0:{ts}:".encode() + req.body)
        if not safe_equals(expected, req.headers.get("x-zm-signature")):
            raise VerificationError("bad Zoom signature")

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        self.verify(req)
        payload = json.loads(req.body or b"{}")
        if payload.get("event") == "endpoint.url_validation":
            plain = (payload.get("payload") or {}).get("plainToken", "")
            enc = hmac_hex(config.env("ZOOM_WEBHOOK_SECRET") or "", plain.encode())
            return WebhookResult(body={"plainToken": plain, "encryptedToken": enc})
        msg = self.parse_event(payload)
        return WebhookResult(body={"ok": True}, loaders=[ready(msg)] if msg else [])

    @staticmethod
    def parse_event(payload: dict) -> CanonicalMessage | None:
        if payload.get("event") != "chat_message.sent":
            return None
        obj = ((payload.get("payload") or {}).get("object")) or {}
        operator = (payload.get("payload") or {}).get("operator") or obj.get("sender")
        channel = obj.get("channel_jid") or obj.get("to_jid") or obj.get("channel_id")
        if not channel or not obj.get("id"):
            return None
        if operator and operator == config.env("ZOOM_BOT_JID"):
            return None
        return CanonicalMessage(
            platform=Platform.ZOOM,
            channel_id=channel,
            message_id=str(obj["id"]),
            sender_id=str(operator or "unknown"),
            sender_name=obj.get("sender_display_name"),
            text=obj.get("message", ""),
            thread_id=obj.get("reply_main_message_id"),
            timestamp=str(obj.get("date_time") or obj.get("timestamp") or ""),
        )

    def _access_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._token[1] - 60:
                return self._token[0]
            basic = base64.b64encode(f"{config.env('ZOOM_CLIENT_ID')}:{config.env('ZOOM_CLIENT_SECRET')}".encode())
            resp = requests.post("https://zoom.us/oauth/token", params={"grant_type": "client_credentials"},
                                 headers={"Authorization": f"Basic {basic.decode()}"}, timeout=HTTP_TIMEOUT)
            raise_for_response(resp, "Zoom token")
            data = resp.json()
            self._token = (data["access_token"], time.time() + int(data.get("expires_in", 3600)))
            return self._token[0]

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        body: dict[str, Any] = {
            "robot_jid": config.env("ZOOM_BOT_JID"), "to_jid": channel_id, "account_id": config.env("ZOOM_ACCOUNT_ID"),
            "content": {"head": {"text": f"{out.author} ({out.source_label})"},
                        "body": [{"type": "message", "text": truncate(out.text)}]},
        }
        resp = requests.post(f"{API}/im/chat/messages", json=body, timeout=HTTP_TIMEOUT,
                             headers={"Authorization": f"Bearer {self._access_token()}"})
        raise_for_response(resp, "Zoom chatbot message")
        return str((resp.json() or {}).get("message_id", ""))
