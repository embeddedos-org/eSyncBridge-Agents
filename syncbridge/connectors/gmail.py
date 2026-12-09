"""Gmail connector: email -> chat, and chat -> email.

Inbound: Gmail API watch -> Cloud Pub/Sub topic -> push subscription to https://<host>/sync/webhooks/gmail.
  1. Create a Pub/Sub topic; grant gmail-api-push@system.gserviceaccount.com the Publisher role on it.
  2. Create a *push* subscription to the URL above with authentication enabled: pick a service account
     (GMAIL_PUSH_SA_EMAIL) and an audience (GMAIL_PUSH_AUDIENCE, e.g. the URL). Every push then carries a
     Google-signed token that is verified here, including the exact service-account email.
  3. Start watching each mailbox (renew at least every 7 days, e.g. daily from cron):
       syncbridge-gmail-watch <mailbox> projects/<project>/topics/<topic>
  On each push SyncBridge lists the newest INBOX messages (metadata only) and bridges those received in the last
  GMAIL_MAX_AGE_MINUTES (default 15); already-seen ids are dropped by the normal dedup, so no state is kept here.

Outbound: Gmail API messages.send from the mailbox to the recipients allow-listed for it in
          GMAIL_OUTBOUND_RECIPIENTS. See email_common.py for loop prevention (X-SyncBridge header).

Credentials (one of):
  * Google Workspace: GMAIL_SERVICE_ACCOUNT_JSON = a service account with domain-wide delegation for the scopes
    below; SyncBridge impersonates each mailbox.
  * Personal Gmail / single mailbox: GMAIL_OAUTH_CLIENT_ID, GMAIL_OAUTH_CLIENT_SECRET, GMAIL_OAUTH_REFRESH_TOKEN
    (an OAuth refresh token for that mailbox, granted the scopes below).
Scopes: gmail.metadata (inbound, sender + subject only) or gmail.readonly if GMAIL_INCLUDE_PREVIEW=true (adds the
snippet); gmail.send if outbound is used.

Bridge channel id format for Gmail: the mailbox address, e.g. "team@example.com".

Env: GMAIL_PUSH_AUDIENCE, GMAIL_PUSH_SA_EMAIL, one credential set above, GMAIL_INCLUDE_PREVIEW (optional),
     GMAIL_MAX_AGE_MINUTES (optional), GMAIL_OUTBOUND_RECIPIENTS (optional JSON: {"<mailbox>": ["team@example.com"]}).
"""
from __future__ import annotations

import base64
import json
import logging
import sys
import threading
import time
from email.message import EmailMessage
from typing import Any

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from . import email_common, google_certs
from .base import (
    HTTP_TIMEOUT,
    Connector,
    DeliveryError,
    VerificationError,
    WebhookRequest,
    WebhookResult,
    raise_for_response,
)

log = logging.getLogger(__name__)

API = "https://gmail.googleapis.com/gmail/v1/users"
SCOPE_METADATA = "https://www.googleapis.com/auth/gmail.metadata"
SCOPE_READONLY = "https://www.googleapis.com/auth/gmail.readonly"
SCOPE_SEND = "https://www.googleapis.com/auth/gmail.send"
OAUTH_ENV = ("GMAIL_OAUTH_CLIENT_ID", "GMAIL_OAUTH_CLIENT_SECRET", "GMAIL_OAUTH_REFRESH_TOKEN")


def _read_scope() -> str:
    return SCOPE_READONLY if config.env_bool("GMAIL_INCLUDE_PREVIEW") else SCOPE_METADATA


class GmailConnector(Connector):
    platform = Platform.GMAIL
    required_env = ("GMAIL_PUSH_AUDIENCE", "GMAIL_PUSH_SA_EMAIL")

    def __init__(self):
        self._lock = threading.Lock()
        self._creds: dict[tuple[str, str], Any] = {}

    def is_configured(self) -> bool:
        has_creds = bool(config.env("GMAIL_SERVICE_ACCOUNT_JSON")) or all(config.env(v) for v in OAUTH_ENV)
        return super().is_configured() and has_creds

    # ---- auth ---------------------------------------------------------------------------------------------------

    def _token(self, mailbox: str, scope: str) -> str:
        from google.auth.exceptions import TransportError
        from google.auth.transport.requests import Request

        with self._lock:
            creds = self._creds.get((mailbox, scope))
            if creds is None:
                info = config.env_json("GMAIL_SERVICE_ACCOUNT_JSON")
                if info:
                    from google.oauth2 import service_account

                    creds = service_account.Credentials.from_service_account_info(
                        info, scopes=[scope], subject=mailbox)
                elif all(config.env(v) for v in OAUTH_ENV):
                    from google.oauth2.credentials import Credentials

                    creds = Credentials(None, refresh_token=config.env("GMAIL_OAUTH_REFRESH_TOKEN"),
                                        client_id=config.env("GMAIL_OAUTH_CLIENT_ID"),
                                        client_secret=config.env("GMAIL_OAUTH_CLIENT_SECRET"),
                                        token_uri="https://oauth2.googleapis.com/token",  # noqa: S106 - public URL
                                        scopes=[scope])
                else:
                    raise DeliveryError("No Gmail credentials configured", retryable=False)
                self._creds[(mailbox, scope)] = creds
            if not creds.valid:
                try:
                    creds.refresh(Request())
                except TransportError as e:  # token endpoint unreachable: nothing was posted, safe to retry
                    raise DeliveryError(f"Gmail token refresh failed: {e}", retryable=True) from e
            token = creds.token
            if not token:
                raise DeliveryError("Gmail credentials returned no access token", retryable=True)
            return token

    def _get(self, mailbox: str, path: str, params: dict | None = None) -> dict:
        resp = requests.get(f"{API}/{mailbox}/{path}", params=params, timeout=HTTP_TIMEOUT,
                            headers={"Authorization": f"Bearer {self._token(mailbox, _read_scope())}"})
        raise_for_response(resp, f"Gmail GET {path}")
        return resp.json()

    # ---- inbound ------------------------------------------------------------------------------------------------

    def verify(self, req: WebhookRequest) -> None:
        auth = req.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise VerificationError("missing bearer token")
        from google.oauth2 import id_token

        try:
            claims = id_token.verify_oauth2_token(auth[7:].strip(), google_certs.request(),
                                                  audience=config.env("GMAIL_PUSH_AUDIENCE"))
        except Exception as e:
            raise VerificationError("invalid Pub/Sub push token") from e
        if claims.get("email") != config.env("GMAIL_PUSH_SA_EMAIL") or not claims.get("email_verified", False):
            raise VerificationError("unexpected Pub/Sub push service account")

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        self.verify(req)
        envelope = json.loads(req.body or b"{}")
        data = (envelope.get("message") or {}).get("data")
        try:
            note = json.loads(base64.b64decode(data or "").decode() or "{}")
        except (ValueError, UnicodeDecodeError):
            note = {}
        mailbox = note.get("emailAddress")
        if not mailbox:
            return WebhookResult(body={"ok": True})  # ack and drop anything malformed
        return WebhookResult(body={"ok": True}, loaders=[lambda: self.recent(mailbox)])

    def recent(self, mailbox: str) -> list[CanonicalMessage]:
        """Newest INBOX messages (runs after the HTTP response). The engine drops ids it has already seen."""
        listing = self._get(mailbox, "messages", {"labelIds": "INBOX", "maxResults": 10})
        found = (self.fetch(mailbox, m["id"]) for m in listing.get("messages", []))
        return [m for m in found if m is not None]

    def fetch(self, mailbox: str, message_id: str) -> CanonicalMessage | None:
        m = self._get(mailbox, f"messages/{message_id}",
                      {"format": "metadata", "metadataHeaders": ["From", "Subject", email_common.SYNC_HEADER]})
        return self.parse_message(mailbox, m)

    @staticmethod
    def parse_message(mailbox: str, m: dict, now: float | None = None) -> CanonicalMessage | None:
        headers = (m.get("payload") or {}).get("headers") or []
        if email_common.has_sync_header(headers):
            return None  # a message SyncBridge itself sent
        try:
            received = int(m.get("internalDate", "0")) / 1000
        except ValueError:
            received = 0
        max_age = config.env_int("GMAIL_MAX_AGE_MINUTES", 15) * 60
        if (now or time.time()) - received > max_age:
            return None  # older mail already in the inbox when the watch started
        h = {(x.get("name") or "").lower(): x.get("value", "") for x in headers}
        sender = h.get("from", "unknown")
        name, _, addr = sender.rpartition("<")
        preview = m.get("snippet", "") if config.env_bool("GMAIL_INCLUDE_PREVIEW") else ""
        return CanonicalMessage(
            platform=Platform.GMAIL,
            channel_id=mailbox,
            message_id=m["id"],
            sender_id=(addr.rstrip(">").strip() or sender),
            sender_name=(name.strip().strip('"') or addr.rstrip(">").strip() or sender),
            text=preview,
            subject=h.get("subject") or "(no subject)",
            timestamp=m.get("internalDate"),
            kind="notification",
        )

    # ---- outbound -----------------------------------------------------------------------------------------------

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        recipients = email_common.recipients_for("GMAIL_OUTBOUND_RECIPIENTS", channel_id)
        msg = EmailMessage()
        msg["From"] = channel_id
        msg["To"] = ", ".join(recipients)
        msg["Subject"] = email_common.subject_for(out)
        msg[email_common.SYNC_HEADER] = email_common.tag_value()
        msg.set_content(email_common.body_for(out))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        resp = requests.post(f"{API}/{channel_id}/messages/send", json={"raw": raw}, timeout=HTTP_TIMEOUT,
                             headers={"Authorization": f"Bearer {self._token(channel_id, SCOPE_SEND)}"})
        raise_for_response(resp, "Gmail send")
        return resp.json().get("id", "")


def watch(mailbox: str, topic: str) -> dict:
    """Start (or renew) the Gmail push watch for a mailbox. Must be renewed at least every 7 days."""
    conn = GmailConnector()
    resp = requests.post(f"{API}/{mailbox}/watch", timeout=HTTP_TIMEOUT,
                         headers={"Authorization": f"Bearer {conn._token(mailbox, _read_scope())}"},
                         json={"topicName": topic, "labelIds": ["INBOX"], "labelFilterBehavior": "INCLUDE"})
    raise_for_response(resp, "Gmail watch")
    return resp.json()


def watch_cli() -> None:
    if len(sys.argv) != 3:
        print("usage: syncbridge-gmail-watch <mailbox> projects/<project>/topics/<topic>")
        sys.exit(2)
    print(json.dumps(watch(sys.argv[1], sys.argv[2]), indent=2))
