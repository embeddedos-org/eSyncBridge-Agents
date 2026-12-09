"""Outlook / Microsoft 365 mail connector: email -> chat notifications (inbound only).

Inbound: Graph change notifications on a mailbox folder, e.g. resource users/{user-id}/mailFolders('inbox')/messages
         POST to https://<host>/webhooks/outlook.
Privacy default: only sender and subject are bridged. Set OUTLOOK_INCLUDE_PREVIEW=true to also bridge the
Graph bodyPreview (first ~255 characters). Full bodies and attachments are never bridged.

Bridge channel id format for Outlook: the mailbox user id from the notification resource.

Env: MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET, OUTLOOK_CLIENT_STATE, OUTLOOK_INCLUDE_PREVIEW (optional).
"""
from __future__ import annotations

import re

from .. import config
from ..models import CanonicalMessage, Platform
from . import msgraph
from .base import Connector, WebhookRequest, WebhookResult

RESOURCE_RE = re.compile(r"users/(?P<user>[^/]+)/messages/(?P<msg>[^/?]+)", re.IGNORECASE)


class OutlookConnector(Connector):
    platform = Platform.OUTLOOK
    required_env = (*msgraph.MS_ENV, "OUTLOOK_CLIENT_STATE")
    can_send = False

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        early, notes = msgraph.handle_notifications(req, "OUTLOOK_CLIENT_STATE")
        if early:
            return early
        loaders = []
        for n in notes:
            resource = n.get("resource") or ""
            if RESOURCE_RE.search(resource):
                loaders.append(lambda r=resource: self.fetch(r))
        return WebhookResult(status=202, body={"ok": True}, loaders=loaders)

    def fetch(self, resource: str) -> CanonicalMessage | None:
        fields = "id,subject,from,bodyPreview,receivedDateTime,hasAttachments"
        m = msgraph.graph_get(resource, params={"$select": fields})
        return self.parse_message(resource, m)

    @staticmethod
    def parse_message(resource: str, m: dict) -> CanonicalMessage | None:
        match = RESOURCE_RE.search(resource)
        if not match:
            return None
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
