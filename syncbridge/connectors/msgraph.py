"""Microsoft Graph helpers shared by the Teams and Outlook connectors.

App registration (Entra ID -> App registrations), application permissions, admin-consented:
  * Teams inbound:   ChannelMessage.Read.All   (protected API; Microsoft may require a request form)
  * Outlook inbound: Mail.Read  (scope it to specific mailboxes with an Exchange application access policy)

Env: MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET.

Graph change-notification subscriptions expire (channel messages: ~1 hour, mail: up to ~7 days) and must be
renewed. Create one with:  syncbridge-graph-subscribe <resource> <notification-url> <client-state> [minutes]
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser

import requests

from .. import config
from .base import HTTP_TIMEOUT, VerificationError, WebhookRequest, WebhookResult, raise_for_response, safe_equals

GRAPH = "https://graph.microsoft.com/v1.0"
MS_ENV = ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET")

_token_lock = threading.Lock()
_token: dict = {"value": None, "expires": 0.0}


def app_token() -> str:
    with _token_lock:
        if _token["value"] and time.time() < _token["expires"] - 60:
            return _token["value"]
        resp = requests.post(
            f"https://login.microsoftonline.com/{config.env('MS_TENANT_ID')}/oauth2/v2.0/token",
            data={"grant_type": "client_credentials", "client_id": config.env("MS_CLIENT_ID"),
                  "client_secret": config.env("MS_CLIENT_SECRET"), "scope": "https://graph.microsoft.com/.default"},
            timeout=HTTP_TIMEOUT,
        )
        raise_for_response(resp, "Microsoft token")
        data = resp.json()
        _token.update(value=data["access_token"], expires=time.time() + int(data.get("expires_in", 3600)))
        return _token["value"]


def graph_get(path: str, params: dict | None = None) -> dict:
    resp = requests.get(f"{GRAPH}/{path.lstrip('/')}", params=params, timeout=HTTP_TIMEOUT,
                        headers={"Authorization": f"Bearer {app_token()}"})
    raise_for_response(resp, f"Graph GET {path}")
    return resp.json()


def handle_notifications(req: WebhookRequest, client_state_env: str) -> tuple[WebhookResult | None, list[dict]]:
    """Common Graph webhook handling. Returns (early response, verified notifications)."""
    token = req.query.get("validationToken")
    if token is not None:  # subscription handshake: echo the token as text/plain within 10 seconds
        return WebhookResult(body=token, media_type="text/plain"), []
    expected = config.env(client_state_env) or ""
    payload = json.loads(req.body or b"{}")
    notes = payload.get("value") if isinstance(payload, dict) else None
    if not isinstance(notes, list) or not all(isinstance(n, dict) for n in notes):
        raise VerificationError("malformed Graph notification payload")
    for n in notes:  # every notification must carry our secret clientState
        if not safe_equals(str(n.get("clientState", "")), expected):
            raise VerificationError("bad Graph clientState")
    return None, notes


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html or "")
    return re.sub(r"\s+", " ", "".join(parser.parts)).strip()


def create_subscription(resource: str, notification_url: str, client_state: str, minutes: int = 55,
                        change_type: str = "created") -> dict:
    expires = (datetime.now(UTC) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.0000000Z")
    resp = requests.post(
        f"{GRAPH}/subscriptions", timeout=HTTP_TIMEOUT, headers={"Authorization": f"Bearer {app_token()}"},
        json={"changeType": change_type, "notificationUrl": notification_url, "resource": resource,
              "expirationDateTime": expires, "clientState": client_state},
    )
    raise_for_response(resp, "Graph create subscription")
    return resp.json()


def subscribe_cli() -> None:
    if len(sys.argv) < 4:
        print(__doc__)
        sys.exit(2)
    minutes = int(sys.argv[4]) if len(sys.argv) > 4 else 55
    sub = create_subscription(sys.argv[1], sys.argv[2], sys.argv[3], minutes)
    print(json.dumps({k: sub.get(k) for k in ("id", "resource", "expirationDateTime")}, indent=2))
