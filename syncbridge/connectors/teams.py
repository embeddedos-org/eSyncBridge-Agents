"""Microsoft Teams connector.

Inbound:  Graph change notifications for channel messages
          resource: /teams/{team-id}/channels/{channel-id}/messages   (POST to https://<host>/webhooks/teams)
Outbound: a Teams Workflows webhook per channel ("Post to a channel when a webhook request is received").
          Free with any Microsoft 365 tenant, no bot registration needed.

Bridge channel id format for Teams: "<team-id>/<channel-id>".

Limitations (v0.1): Workflows webhooks return no message id, so replies to a bridged copy *in Teams* cannot be
threaded back to the origin, and echo suppression relies on skipping app-authored messages. A Bot Framework
outbound path (planned) removes both limits.

Env: MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET, TEAMS_CLIENT_STATE,
     TEAMS_OUTBOUND_WEBHOOKS = JSON object {"<team-id>/<channel-id>": "<workflow webhook url>"}
"""
from __future__ import annotations

import functools
import re
from typing import Any
from urllib.parse import quote

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from . import msgraph
from .base import (
    HTTP_TIMEOUT,
    Connector,
    DeliveryError,
    Loader,
    WebhookRequest,
    WebhookResult,
    raise_for_response,
    truncate,
)

RESOURCE_RE = re.compile(
    r"teams\('(?P<team>[^']+)'\)/channels\('(?P<channel>[^']+)'\)/messages\('(?P<msg>[^']+)'\)"
    r"(?:/replies\('(?P<reply>[^']+)'\))?"
)


class TeamsConnector(Connector):
    platform = Platform.TEAMS
    required_env = (*msgraph.MS_ENV, "TEAMS_CLIENT_STATE")

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        early, notes = msgraph.handle_notifications(req, "TEAMS_CLIENT_STATE")
        if early:
            return early
        loaders: list[Loader] = []
        for n in notes:
            path = self.resource_path(str(n.get("resource") or ""))
            if path:
                loaders.append(functools.partial(self.fetch, path))
        return WebhookResult(status=202, body={"ok": True}, loaders=loaders)

    @staticmethod
    def resource_path(resource: str) -> str | None:
        """Exact-match the notification resource and rebuild the Graph path from its ids (never fetch raw input)."""
        m = RESOURCE_RE.fullmatch(resource.lstrip("/"))
        if not m:
            return None
        q = lambda v: quote(v, safe="@:.-_")
        path = f"teams('{q(m['team'])}')/channels('{q(m['channel'])}')/messages('{q(m['msg'])}')"
        return path + (f"/replies('{q(m['reply'])}')" if m["reply"] else "")

    def fetch(self, resource: str) -> CanonicalMessage | None:
        return self.parse_message(resource, msgraph.graph_get(resource))

    @staticmethod
    def parse_message(resource: str, m: dict) -> CanonicalMessage | None:
        match = RESOURCE_RE.search(resource)
        if not match or m.get("messageType", "message") != "message":
            return None
        sender = m.get("from") or {}
        if sender.get("application") or not sender.get("user"):
            return None  # bots, workflows and our own posts
        body = m.get("body") or {}
        text = body.get("content", "")
        if body.get("contentType") == "html":
            text = msgraph.html_to_text(text)
        user = sender["user"]
        return CanonicalMessage(
            platform=Platform.TEAMS,
            channel_id=f"{match['team']}/{match['channel']}",
            message_id=match["reply"] or match["msg"],
            sender_id=user.get("id", "unknown"),
            sender_name=user.get("displayName"),
            text=text,
            thread_id=match["msg"] if match["reply"] else None,
            timestamp=m.get("createdDateTime"),
            has_attachments=bool(m.get("attachments")),
        )

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        hooks = config.env_json("TEAMS_OUTBOUND_WEBHOOKS", {}) or {}
        url = hooks.get(channel_id)
        if not url:
            raise DeliveryError(f"No TEAMS_OUTBOUND_WEBHOOKS entry for {channel_id}", retryable=False)
        card: dict[str, Any] = {
            "type": "AdaptiveCard", "version": "1.4",
            "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "body": [
                {"type": "TextBlock", "text": f"{out.author} ({out.source_label})", "weight": "Bolder", "wrap": True},
                *([{"type": "TextBlock", "text": out.subject, "wrap": True, "isSubtle": True}] if out.subject else []),
                {"type": "TextBlock", "text": truncate(out.text), "wrap": True},
            ],
        }
        payload: dict[str, Any] = {"type": "message", "attachments": [
            {"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}
        resp = requests.post(url, json=payload, timeout=HTTP_TIMEOUT)
        raise_for_response(resp, "Teams workflow webhook")
        return ""  # Workflows does not return a message id
