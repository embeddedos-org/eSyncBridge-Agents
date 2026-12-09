"""Connector contract. One connector per platform; each owns its webhook verification, parsing and sending."""
from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import requests

from .. import config
from ..models import CanonicalMessage, OutboundMessage, Platform
from ..retry_after import retry_after_header

HTTP_TIMEOUT = 15


class VerificationError(Exception):
    """Inbound request failed authenticity checks. Maps to HTTP 401."""


class DeliveryError(Exception):
    """Outbound send failed. `retryable` tells the engine whether to try again; `retry_after` (seconds), when the
    platform sent a Retry-After hint, tells it how long to wait first."""

    def __init__(self, message: str, retryable: bool = True, retry_after: float | None = None):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass
class WebhookRequest:
    headers: Mapping[str, str]  # lower-cased names
    query: Mapping[str, str]
    body: bytes


# A loader returns the normalized message (or a list of them), or None to skip. Loaders run after the HTTP
# response is sent, so they may call the platform API (e.g. Webex, Graph and Gmail pushes carry only ids).
Loader = Callable[[], CanonicalMessage | list[CanonicalMessage] | None]


@dataclass
class WebhookResult:
    status: int = 200
    body: dict | str | None = None
    media_type: str = "application/json"
    loaders: list[Loader] = field(default_factory=list)


def ready(msg: CanonicalMessage) -> Loader:
    return lambda: msg


class Connector:
    platform: Platform
    required_env: tuple[str, ...] = ()
    can_receive: bool = True
    can_send: bool = True

    def is_configured(self) -> bool:
        return all(config.env(name) for name in self.required_env)

    def handle_webhook(self, req: WebhookRequest) -> WebhookResult:
        raise NotImplementedError

    def send(self, channel_id: str, out: OutboundMessage) -> str:
        """Post to the destination channel and return the platform's message id ('' if the platform gives none)."""
        raise DeliveryError(f"{self.platform} does not support sending", retryable=False)

    def display_name(self, msg: CanonicalMessage) -> str:
        return msg.sender_name or msg.sender_id

    def format_text(self, out: OutboundMessage) -> str:
        header = f"{out.author} ({out.source_label})"
        if out.subject:
            header += f" - {out.subject}"
        return f"{header}: {out.text}" if out.text else header


# ---- shared helpers ---------------------------------------------------------------------------------------------

def safe_equals(a: str | None, b: str | None) -> bool:
    """Constant-time comparison that never raises (non-ASCII header values make compare_digest raise on str)."""
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8", "surrogateescape"), b.encode("utf-8", "surrogateescape"))


def hmac_hex(secret: str, data: bytes, algo=hashlib.sha256) -> str:
    return hmac.new(secret.encode(), data, algo).hexdigest()


def check_timestamp(ts: str | None, max_skew: int = 300) -> None:
    try:
        ts_int = int(ts or "")
    except ValueError as e:
        raise VerificationError("missing or bad timestamp") from e
    if abs(time.time() - ts_int) > max_skew:
        raise VerificationError("stale request timestamp")


def raise_for_response(resp: requests.Response, what: str) -> None:
    """Raise DeliveryError for HTTP >= 400. 429, 5xx and Google's 403 rate-limit errors are retryable; 429 and 503
    carry the Retry-After hint (delta-seconds or HTTP-date, clamped) when the platform sent one."""
    status = resp.status_code
    if status < 400:
        return
    text = resp.text or ""
    # Gmail and other Google APIs report quota throttling as 403 rateLimitExceeded / userRateLimitExceeded.
    google_throttle = status == 403 and "ratelimitexceeded" in text.lower()
    retryable = status == 429 or status >= 500 or google_throttle
    retry_after = retry_after_header(resp) if status in (429, 503) else None
    raise DeliveryError(f"{what} failed: HTTP {status} {text[:200]}", retryable=retryable, retry_after=retry_after)


def truncate(text: str, limit: int | None = None) -> str:
    limit = limit or config.max_text_chars()
    return text if len(text) <= limit else text[: limit - 1] + "…"
