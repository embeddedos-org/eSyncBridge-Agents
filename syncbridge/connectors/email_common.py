"""Helpers shared by the mailbox connectors (Outlook, Gmail).

Outbound mail safety:
  * Mail is only sent to recipients on an explicit per-mailbox allow-list
    (OUTLOOK_OUTBOUND_RECIPIENTS / GMAIL_OUTBOUND_RECIPIENTS = {"<mailbox>": ["team@example.com", ...]}).
    Without an entry for the mailbox, sending fails permanently. Chat content is never mailed anywhere else.
  * Every message SyncBridge sends carries the header X-SyncBridge (value SYNCBRIDGE_EMAIL_TAG, default "1").
    Inbound mail with that header (and value, if a tag is set) is ignored,
    so an Outlook <-> Gmail bridge (or a recipient list that includes the mailbox itself) cannot loop.
"""
from __future__ import annotations

import re

from .. import config
from ..models import OutboundMessage
from .base import DeliveryError, truncate

SYNC_HEADER = "X-SyncBridge"
_EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


def recipients_for(env_name: str, mailbox: str) -> list[str]:
    mapping = config.env_json(env_name, {}) or {}
    raw = mapping.get(mailbox) if isinstance(mapping, dict) else None
    recipients = [r.strip() for r in (raw or []) if isinstance(r, str) and _EMAIL_RE.match(r.strip())]
    if not recipients:
        raise DeliveryError(f"No {env_name} entry for mailbox {mailbox}; outbound mail is off", retryable=False)
    return recipients


def subject_for(out: OutboundMessage) -> str:
    prefix = config.env("EMAIL_SUBJECT_PREFIX", "[SyncBridge]")
    if out.subject:  # e.g. Outlook -> Gmail keeps the original subject
        return truncate(f"{prefix} {out.subject}", 250)
    return truncate(f"{prefix} {out.author} ({out.source_label})", 250)


def body_for(out: OutboundMessage) -> str:
    lines = [f"From: {out.author} ({out.source_label})"]
    if out.subject:
        lines.append(f"Subject: {out.subject}")
    lines += ["", out.text or "(no text)", "", "-- ", "Sent by SyncBridge. Replies to this email are not bridged back."]
    return truncate("\n".join(lines), 20000)


def tag_value() -> str:
    """Value of the X-SyncBridge header. Set SYNCBRIDGE_EMAIL_TAG to a private random string so outsiders can't
    suppress their own mail from being bridged by adding the header themselves."""
    return config.env("SYNCBRIDGE_EMAIL_TAG", "1") or "1"


def has_sync_header(headers: list[dict]) -> bool:
    tag = tag_value()
    return any((h.get("name") or "").lower() == SYNC_HEADER.lower() and (tag == "1" or h.get("value") == tag)
               for h in headers or [])
