"""Cisco Webex connector (webhooks in, REST out).

Setup (developer.webex.com):
  * Create a Bot; copy its access token and email.
  * Create a webhook: resource=messages, event=created, targetUrl=https://<host>/webhooks/webex,
    secret=<WEBEX_WEBHOOK_SECRET>.
  * Add the bot to each space you bridge. Note: in group spaces Webex bots only receive messages that @mention them.

Env: WEBEX_BOT_TOKEN, WEBEX_WEBHOOK_SECRET, WEBEX_BOT_EMAIL.
"""
from __future__ import annotations

import hashlib
import hmac
import json

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from .base import (
    HTTP_TIMEOUT,
    Connector,
    VerificationError,
    WebhookRequest,
    WebhookResult,
    hmac_hex,
    raise_for_response,
    truncate,
)

API = "https://webexapis.com/v1"


class WebexConnector(Connector):
    platform = Platform.WEBEX
    required_env = ("WEBEX_BOT_TOKEN", "WEBEX_WEBHOOK_SECRET", "WEBEX_BOT_EMAIL")

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {config.env('WEBEX_BOT_TOKEN')}"}

    def verify(self, req: WebhookRequest) -> None:
        expected = hmac_hex(config.env("WEBEX_WEBHOOK_SECRET") or "", req.body, hashlib.sha1)
        if not hmac.compare_digest(expected, req.headers.get("x-spark-signature", "")):
            raise VerificationError("bad Webex signature")

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        self.verify(req)
        payload = json.loads(req.body or b"{}")
        data = payload.get("data") or {}
        if payload.get("resource") != "messages" or payload.get("event") != "created":
            return WebhookResult(body={"ok": True})
        if (data.get("personEmail") or "").lower() == (config.env("WEBEX_BOT_EMAIL") or "").lower():
            return WebhookResult(body={"ok": True})  # our own post
        message_id = data.get("id")
        if not message_id:
            return WebhookResult(body={"ok": True})
        return WebhookResult(body={"ok": True}, loaders=[lambda: self.fetch(message_id)])

    def fetch(self, message_id: str) -> CanonicalMessage | None:
        resp = requests.get(f"{API}/messages/{message_id}", headers=self._headers(), timeout=HTTP_TIMEOUT)
        raise_for_response(resp, "Webex get message")
        return self.parse_message(resp.json())

    @staticmethod
    def parse_message(m: dict) -> CanonicalMessage | None:
        if (m.get("personEmail") or "").lower() == (config.env("WEBEX_BOT_EMAIL") or "").lower():
            return None
        return CanonicalMessage(
            platform=Platform.WEBEX,
            channel_id=m["roomId"],
            message_id=m["id"],
            sender_id=m.get("personId", "unknown"),
            sender_name=m.get("personEmail"),
            text=m.get("text", ""),
            thread_id=m.get("parentId"),
            timestamp=m.get("created"),
            has_attachments=bool(m.get("files")),
        )

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        body = {"roomId": channel_id, "text": truncate(self.format_text(out), 7000)}  # plain text: no markdown/mentions
        if out.thread_id:
            body["parentId"] = out.thread_id
        resp = requests.post(f"{API}/messages", json=body, headers=self._headers(), timeout=HTTP_TIMEOUT)
        raise_for_response(resp, "Webex create message")
        return resp.json()["id"]
