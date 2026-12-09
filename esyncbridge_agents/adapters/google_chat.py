"""Google Chat (Google Workspace) adapter.

Google Cloud Console -> Google Chat API -> Configuration:
  * Connection: HTTP endpoint URL = https://<gateway>/webhooks/google-chat
  * Authentication audience: "Project number" (set GOOGLE_CHAT_AUDIENCE to the project number; recommended)
    or "HTTP endpoint URL" (set GOOGLE_CHAT_AUDIENCE to that URL, and GOOGLE_CHAT_TOKEN_EMAIL to the exact
    service-account email Google signs with for your app, e.g. the Workspace add-ons service agent).
  * Visibility: your Workspace domain, so everyone at the organization can add the app.

Every request carries a Google-signed bearer token; it is verified before anything runs.
Handles both the classic Chat event format and the Workspace add-on event format.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from .. import ai, config

log = logging.getLogger(__name__)
router = APIRouter()

CHAT_ISSUER = "chat@system.gserviceaccount.com"
CHAT_CERTS = f"https://www.googleapis.com/service_accounts/v1/metadata/x509/{CHAT_ISSUER}"


def verify_google_token(authorization: str | None) -> None:
    audience = config.env("GOOGLE_CHAT_AUDIENCE")
    if not audience:
        raise HTTPException(503, "GOOGLE_CHAT_AUDIENCE is not configured")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    token = authorization[7:].strip()
    from google.oauth2 import id_token

    from syncbridge.connectors.google_certs import request as cached_request  # caches Google's certs

    try:
        if audience.startswith("http"):
            # Audience = endpoint URL: Google-signed OIDC token for the add-on / Chat service account.
            claims = id_token.verify_oauth2_token(token, cached_request(), audience=audience)
            # Exact match: any Google Cloud service account can mint a Google-signed ID token for any audience,
            # so a "*.gserviceaccount.com" suffix check would accept tokens from anyone's project.
            expected = config.env("GOOGLE_CHAT_TOKEN_EMAIL", CHAT_ISSUER)
            if claims.get("email") != expected or not claims.get("email_verified", False):
                raise ValueError("unexpected token email")
        else:
            # Audience = project number: JWT signed by chat@system.gserviceaccount.com.
            claims = id_token.verify_token(token, cached_request(), audience=audience, certs_url=CHAT_CERTS)
            if claims.get("iss") != CHAT_ISSUER:
                raise ValueError("unexpected issuer")
    except Exception as e:
        log.warning("Rejected Google Chat request: %s", e)
        raise HTTPException(401, "Invalid Google Chat token") from e


def extract_text(event: dict) -> tuple[str | None, bool]:
    """Return (message text, is_addon_format)."""
    if "chat" in event:  # Workspace add-on format
        msg = (event["chat"].get("messagePayload") or {}).get("message") or {}
        return (msg.get("argumentText") or msg.get("text")), True
    if event.get("type") == "MESSAGE":
        msg = event.get("message") or {}
        return (msg.get("argumentText") or msg.get("text")), False
    return None, False


def build_response(text: str, addon: bool) -> dict:
    if addon:
        return {"hostAppDataAction": {"chatDataAction": {"createMessageAction": {"message": {"text": text}}}}}
    return {"text": text}


@router.post("/webhooks/google-chat")
async def google_chat_event(request: Request, authorization: str | None = Header(default=None)) -> dict:
    # Token verification and the AI call block (network I/O), so run them off the event loop.
    await run_in_threadpool(verify_google_token, authorization)
    try:
        event = await request.json()
    except ValueError as e:
        raise HTTPException(400, "Malformed payload") from e
    if not isinstance(event, dict):
        raise HTTPException(400, "Malformed payload")
    text, addon = extract_text(event)
    if event.get("type") == "ADDED_TO_SPACE":
        return build_response(f"Hi! I'm {config.agent_name()}. Mention me or send me a message to ask a question.", False)
    if not text:
        return {}
    try:
        answer = await run_in_threadpool(
            ai.ask, [("user", text)], config.system_prompt() + "\n\nYou are replying in Google Chat.")
    except Exception:
        log.exception("AI call failed")
        answer = "Sorry, I hit an error. Please try again."
    return build_response(answer or "", addon)
