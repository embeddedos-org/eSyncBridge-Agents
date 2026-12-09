"""Outlook / Microsoft 365 mail connector: email -> chat, and chat -> email.

Inbound: Graph change notifications on a mailbox folder, e.g. resource users/{user-id}/mailFolders('inbox')/messages
         POST to https://<host>/webhooks/outlook.
Privacy default: only sender and subject are bridged. Set OUTLOOK_INCLUDE_PREVIEW=true to also bridge the
Graph bodyPreview (first ~255 characters). Full bodies and attachments are never bridged.

Outbound: Graph sendMail from the mailbox to the recipients allow-listed for it in OUTLOOK_OUTBOUND_RECIPIENTS
          (application permission Mail.Send; restrict it with an Exchange application access policy).
          See email_common.py for loop prevention (X-SyncBridge header).

Bridge channel id format for Outlook: the mailbox user id (as in the notification resource) or its UPN/email.

Env: MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET, OUTLOOK_CLIENT_STATE, OUTLOOK_INCLUDE_PREVIEW (optional),
     OUTLOOK_OUTBOUND_RECIPIENTS (optional JSON: {"<mailbox>": ["team@example.com"]}).
"""
from __future__ import annotations

import functools
import re
from typing import Any
from urllib.parse import quote

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from . import email_common, msgraph
from .base import HTTP_TIMEOUT, Connector, Loader, WebhookRequest, WebhookResult, raise_for_response

RESOURCE_RE = re.compile(r"users/(?P<user>[^/]+)/messages/(?P<msg>[^/?]+)", re.IGNORECASE)


class OutlookConnector(Connector):
    platform = Platform.OUTLOOK
    required_env = (*msgraph.MS_ENV, "OUTLOOK_CLIENT_STATE")

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        early, notes = msgraph.handle_notifications(req, "OUTLOOK_CLIENT_STATE")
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
        return f"users/{quote(m['user'], safe='@.-_')}/messages/{quote(m['msg'], safe='=-_')}"

    def fetch(self, resource: str) -> CanonicalMessage | None:
        fields = "id,subject,from,bodyPreview,receivedDateTime,hasAttachments,internetMessageHeaders"
        m = msgraph.graph_get(resource, params={"$select": fields})
        return self.parse_message(resource, m)

    @staticmethod
    def parse_message(resource: str, m: dict) -> CanonicalMessage | None:
        match = RESOURCE_RE.search(resource)
        if not match or email_common.has_sync_header(m.get("internetMessageHeaders") or []):
            return None  # not a mail resource, or a message SyncBridge itself sent
        addr = ((m.get("from") or {}).get("emailAddress")) or {}
        preview = m.get("bodyPreview", "") if config.env_bool("OUTLOOK_INCLUDE_PREVIEW") else ""
        return CanonicalMessage(
            platform=Platform.OUTLOOK,
            channel_id=match["user"],
            message_id=m.get("id") or match["msg"],
            sender_id=addr.get("address", "unknown"),
            sender_name=addr.get("name") or addr.get("address"),
            text=preview,
            subject=m.get("subject") or "(no subject)",
            timestamp=m.get("receivedDateTime"),
            kind="notification",
            has_attachments=bool(m.get("hasAttachments")),
        )

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        recipients = email_common.recipients_for("OUTLOOK_OUTBOUND_RECIPIENTS", channel_id)
        message: dict[str, Any] = {
            "subject": email_common.subject_for(out),
            "body": {"contentType": "Text", "content": email_common.body_for(out)},
            "toRecipients": [{"emailAddress": {"address": r}} for r in recipients],
            "internetMessageHeaders": [{"name": email_common.SYNC_HEADER, "value": email_common.tag_value()}],
        }
        resp = requests.post(f"{msgraph.GRAPH}/users/{channel_id}/sendMail", timeout=HTTP_TIMEOUT,
                             headers={"Authorization": f"Bearer {msgraph.app_token()}"},
                             json={"message": message, "saveToSentItems": True})
        raise_for_response(resp, "Graph sendMail")
        return ""  # sendMail returns 202 with no message id
