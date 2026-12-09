"""Google Chat connector (HTTP endpoint app in, Chat API as the app out).

Google Cloud Console -> Google Chat API -> Configuration:
  * Connection: HTTP endpoint URL = https://<host>/webhooks/google_chat
  * Authentication audience: "Project number" (set SYNC_GOOGLE_CHAT_AUDIENCE to it) or "HTTP endpoint URL".
  * Create a service account for the app; put its JSON key in SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON (used to post).

Note: in spaces, an HTTP Chat app receives messages only when it is @mentioned (or via slash commands).
Receiving every space message needs the Google Workspace Events API (planned).

Security: tokens are verified against Google's certs AND the exact issuer/service-account email. A suffix check
such as "endswith gserviceaccount.com" is not enough: any Google Cloud service account can mint a Google-signed
ID token for an arbitrary audience.

Env: SYNC_GOOGLE_CHAT_AUDIENCE, SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON,
     SYNC_GOOGLE_CHAT_TOKEN_EMAIL (only for endpoint-URL audience; the exact email Google uses for your app).
"""
from __future__ import annotations

import json
import logging
import threading

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from . import google_certs
from .base import (
    HTTP_TIMEOUT,
    Connector,
    DeliveryError,
    VerificationError,
    WebhookRequest,
    WebhookResult,
    raise_for_response,
    ready,
    truncate,
)

log = logging.getLogger(__name__)

CHAT_ISSUER = "chat@system.gserviceaccount.com"
CHAT_CERTS = f"https://www.googleapis.com/service_accounts/v1/metadata/x509/{CHAT_ISSUER}"
API = "https://chat.googleapis.com/v1"


def gchat_escape(text: str) -> str:
    """Neutralize <users/...> mention syntax so bridged text cannot ping @all or specific users."""
    return text.replace("<", "‹").replace(">", "›")


class GoogleChatConnector(Connector):
    platform = Platform.GOOGLE_CHAT
    required_env = ("SYNC_GOOGLE_CHAT_AUDIENCE", "SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON")

    def __init__(self):
        self._creds = None
        self._lock = threading.Lock()

    def verify(self, req: WebhookRequest) -> None:
        audience = config.env("SYNC_GOOGLE_CHAT_AUDIENCE") or ""
        auth = req.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise VerificationError("missing bearer token")
        token = auth[7:].strip()
        from google.oauth2 import id_token

        try:
            if audience.startswith("http"):
                claims = id_token.verify_oauth2_token(token, google_certs.request(), audience=audience)
                expected = config.env("SYNC_GOOGLE_CHAT_TOKEN_EMAIL", CHAT_ISSUER)
                if claims.get("email") != expected or not claims.get("email_verified", False):
                    raise ValueError("unexpected token email")
            else:
                claims = id_token.verify_token(token, google_certs.request(), audience=audience,
                                               certs_url=CHAT_CERTS)
                if claims.get("iss") != CHAT_ISSUER:
                    raise ValueError("unexpected issuer")
        except Exception as e:
            log.warning("Rejected Google Chat request: %s", e)
            raise VerificationError("invalid Google Chat token") from e

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        self.verify(req)
        event = json.loads(req.body or b"{}")
        msg = self.parse_event(event)
        return WebhookResult(body={}, loaders=[ready(msg)] if msg else [])  # {} = no synchronous reply

    @staticmethod
    def parse_event(event: dict) -> CanonicalMessage | None:
        if event.get("type") != "MESSAGE":
            return None
        m = event.get("message") or {}
        sender = m.get("sender") or event.get("user") or {}
        if sender.get("type") == "BOT":
            return None
        space = (m.get("space") or event.get("space") or {}).get("name")
        if not space or not m.get("name"):
            return None
        thread = (m.get("thread") or {}).get("name")
        return CanonicalMessage(
            platform=Platform.GOOGLE_CHAT,
            channel_id=space,
            message_id=m["name"],
            sender_id=sender.get("name", "unknown"),
            sender_name=sender.get("displayName"),
            text=(m.get("argumentText") or m.get("text") or "").strip(),
            thread_id=thread if thread and m.get("threadReply") else None,
            timestamp=m.get("createTime"),
            has_attachments=bool(m.get("attachment")),
            aliases=(thread,) if thread else (),  # lets replies in this thread map back to the bridged copies
        )

    def _token(self) -> str:
        from google.auth.exceptions import TransportError
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        with self._lock:
            if self._creds is None:
                info = config.env_json("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON")
                if not info:
                    raise DeliveryError("SYNC_GOOGLE_CHAT_SERVICE_ACCOUNT_JSON is not valid JSON", retryable=False)
                self._creds = service_account.Credentials.from_service_account_info(
                    info, scopes=["https://www.googleapis.com/auth/chat.bot"])
            if not self._creds.valid:
                try:
                    self._creds.refresh(Request())
                except TransportError as e:  # token endpoint unreachable: nothing was posted, safe to retry
                    raise DeliveryError(f"Google Chat token refresh failed: {e}", retryable=True) from e
            return self._creds.token

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        body: dict = {"text": gchat_escape(truncate(self.format_text(out)))}
        params = {}
        if out.thread_id and "/threads/" in out.thread_id:
            body["thread"] = {"name": out.thread_id}
            params["messageReplyOption"] = "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
        resp = requests.post(f"{API}/{channel_id}/messages", json=body, params=params, timeout=HTTP_TIMEOUT,
                             headers={"Authorization": f"Bearer {self._token()}"})
        raise_for_response(resp, "Google Chat create message")
        data = resp.json()
        # Link the thread name: replies arrive with thread.name, and replies are posted into a thread by name.
        return (data.get("thread") or {}).get("name") or data["name"]
