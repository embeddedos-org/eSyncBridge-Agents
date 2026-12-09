"""Sync engine: dedup -> (optional agent) -> route -> render -> deliver with retries -> link ids -> log."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import requests

from . import config
from .connectors.base import Connector, DeliveryError
from .models import LABELS, CanonicalMessage, ChannelRef, OutboundMessage, Platform
from .store import Store

log = logging.getLogger(__name__)

RETRY_BASE_DELAY = 60.0
RETRY_MAX_DELAY = 3600.0


@dataclass
class HandleResult:
    status: str  # "duplicate" | "agent" | "routed" | "no_route"
    delivered: list[ChannelRef] = field(default_factory=list)
    failed: list[ChannelRef] = field(default_factory=list)


class SyncEngine:
    def __init__(self, store: Store, connectors: dict[Platform, Connector], agent=None,
                 max_attempts: int = 3, sleep: Callable[[float], None] = time.sleep, retry_queue: bool | None = None):
        self.retry_queue = config.env_bool("SYNCBRIDGE_RETRY_QUEUE", True) if retry_queue is None else retry_queue
        self.store = store
        self.connectors = connectors
        self.agent = agent
        self.max_attempts = max_attempts
        self.sleep = sleep

    def handle(self, msg: CanonicalMessage) -> HandleResult:
        group_id = self.store.claim_origin(msg)
        if group_id is None:
            return HandleResult("duplicate")  # webhook retry, or an echo of a copy we posted
        for alias in msg.aliases:  # extra ids for the same message, e.g. a Google Chat thread name
            self.store.link(group_id, msg.source, alias)

        source_conn = self.connectors.get(msg.platform)
        author = source_conn.display_name(msg) if source_conn else (msg.sender_name or msg.sender_id)

        if self.agent is not None and self.agent.should_answer(msg):
            return self._answer_with_agent(msg, group_id, author)

        targets = self.store.targets_for(msg.source)
        if not targets:
            return HandleResult("no_route")

        text = msg.text + (" [attachment not synced]" if msg.has_attachments else "")
        result = HandleResult("routed")
        for dest in targets:
            thread = None
            if msg.thread_id:
                thread = self.store.find_linked(msg.source, msg.thread_id, dest)
            out = OutboundMessage(text=text, author=author, source_label=LABELS[msg.platform],
                                  thread_id=thread, subject=msg.subject)
            ok = self._deliver(group_id, msg.platform, dest, out)
            (result.delivered if ok else result.failed).append(dest)
        return result

    def _deliver(self, group_id: str, source: Platform, dest: ChannelRef, out: OutboundMessage) -> bool:
        conn = self.connectors.get(dest.platform)
        if conn is None or not conn.can_send or not conn.is_configured():
            self.store.record_delivery(group_id, source, dest, "skipped", None, 0, "connector not configured")
            return False
        attempt, error, retry_later = 0, None, False
        while attempt < self.max_attempts:
            attempt += 1
            try:
                remote_id = conn.send(dest.channel_id, out)
                if remote_id:
                    self.store.link(group_id, dest, remote_id)
                self.store.record_delivery(group_id, source, dest, "delivered", remote_id or None, attempt)
                return True
            except DeliveryError as e:
                error = str(e)
                retry_later = e.retryable
                if not e.retryable:
                    break
            except requests.ConnectionError as e:  # never reached the platform (incl. connect timeouts): safe to retry
                error = f"{type(e).__name__}: {e}"
                retry_later = True
            except Exception as e:  # noqa: BLE001 - read timeouts, bad responses: the post may have landed, don't repeat
                error = f"{type(e).__name__}: {e}"
                break
            if attempt < self.max_attempts:
                self.sleep(2 ** (attempt - 1))
        log.warning("Delivery to %s:%s failed after %d attempt(s): %s", dest.platform, dest.channel_id, attempt, error)
        if retry_later and self.retry_queue:
            self.store.enqueue_retry(group_id, source, dest, asdict(out), error or "", RETRY_BASE_DELAY,
                                     config.env_int("SYNCBRIDGE_RETRY_HOURS", 24) * 3600)
            self.store.record_delivery(group_id, source, dest, "queued", None, attempt, error)
        else:
            self.store.record_delivery(group_id, source, dest, "failed", None, attempt, error)
        return False

    def process_retries(self, now: float | None = None) -> int:
        """Retry queued deliveries that are due. Returns how many were delivered."""
        now = now or time.time()
        delivered = 0
        for item in self.store.due_retries(now):
            dest = ChannelRef(Platform(item["platform"]), item["channel_id"])
            source = Platform(item["source_platform"])
            if now >= item["expires_at"]:
                self.store.delete_retry(item["id"])
                self.store.record_delivery(item["group_id"], source, dest, "expired", None, item["attempts"],
                                           item["last_error"])
                continue
            conn = self.connectors.get(dest.platform)
            attempts = item["attempts"] + 1
            try:
                if conn is None or not conn.is_configured():
                    raise DeliveryError("connector not configured", retryable=True)
                remote_id = conn.send(dest.channel_id, OutboundMessage(**item["payload"]))
            except (DeliveryError, requests.ConnectionError) as e:
                if isinstance(e, DeliveryError) and not e.retryable:
                    self.store.delete_retry(item["id"])
                    self.store.record_delivery(item["group_id"], source, dest, "failed", None, attempts, str(e))
                else:
                    delay = min(RETRY_BASE_DELAY * (2 ** attempts), RETRY_MAX_DELAY)
                    self.store.reschedule_retry(item["id"], attempts, now + delay, str(e))
                continue
            except Exception as e:  # noqa: BLE001 - ambiguous outcome: never re-send, drop the queued copy
                self.store.delete_retry(item["id"])
                self.store.record_delivery(item["group_id"], source, dest, "failed", None, attempts,
                                           f"{type(e).__name__}: {e}")
                continue
            if remote_id:
                self.store.link(item["group_id"], dest, remote_id)
            self.store.delete_retry(item["id"])
            self.store.record_delivery(item["group_id"], source, dest, "delivered", remote_id or None, attempts,
                                       "delivered from retry queue")
            delivered += 1
        return delivered

    def _answer_with_agent(self, msg: CanonicalMessage, group_id: str, author: str) -> HandleResult:
        """Agent replies go back to the asking channel only; they are never bridged elsewhere."""
        dest = msg.source
        threaded = msg.platform in (Platform.SLACK, Platform.WEBEX)
        thread = (msg.thread_id or msg.message_id) if threaded else msg.thread_id

        def post(text: str) -> bool:
            out = OutboundMessage(text=text, author=self.agent.name, source_label="SyncBridge Agent", thread_id=thread)
            return self._deliver(group_id, msg.platform, dest, out)

        if getattr(self.agent, "accepts_followups", False):
            reply = self.agent.answer(msg, author, later=post)  # e.g. a node task result, posted when it finishes
        else:
            reply = self.agent.answer(msg, author)
        self.store.audit(f"{msg.platform}:{msg.sender_id}", "agent.ask", f"{msg.platform}:{msg.channel_id}")
        ok = post(reply)
        return HandleResult("agent", delivered=[dest] if ok else [], failed=[] if ok else [dest])
