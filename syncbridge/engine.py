"""Sync engine: dedup -> (optional agent) -> route -> render -> deliver with retries -> link ids -> log."""
from __future__ import annotations

import inspect
import logging
import math
import random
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
# Most seconds one delivery may sleep inline (on the request/loader thread) honouring Retry-After hints. A hint that
# would push the total past this hands the message to the retry queue instead. Env: SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS.
INLINE_RETRY_MAX_SECONDS = 5.0
# Backoff delays are stretched by up to this fraction at random so many failed sends don't retry in lockstep.
# Jitter only ever lengthens a delay, so a platform's Retry-After and RETRY_BASE_DELAY stay lower bounds.
JITTER_FRACTION = 0.25


def inline_retry_max_seconds() -> float:
    raw = config.env("SYNCBRIDGE_INLINE_RETRY_MAX_SECONDS")
    try:
        value = float(raw) if raw is not None else INLINE_RETRY_MAX_SECONDS
    except ValueError:
        return INLINE_RETRY_MAX_SECONDS
    return value if value >= 0 and not math.isnan(value) else INLINE_RETRY_MAX_SECONDS


@dataclass
class HandleResult:
    status: str  # "duplicate" | "agent" | "routed" | "no_route"
    delivered: list[ChannelRef] = field(default_factory=list)
    failed: list[ChannelRef] = field(default_factory=list)


def _accepts_reply_to(agent: object) -> bool:
    try:
        params = inspect.signature(agent.answer).parameters  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        return False
    return "reply_to" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


class SyncEngine:
    def __init__(self, store: Store, connectors: dict[Platform, Connector], agent=None,
                 max_attempts: int = 3, sleep: Callable[[float], None] = time.sleep, retry_queue: bool | None = None,
                 rng: Callable[[], float] = random.random, inline_retry_max: float | None = None):
        self.retry_queue = config.env_bool("SYNCBRIDGE_RETRY_QUEUE", True) if retry_queue is None else retry_queue
        self.store = store
        self.connectors = connectors
        self.agent = agent
        self.max_attempts = max_attempts
        self.sleep = sleep
        self.rng = rng  # returns [0, 1); injectable so tests can pin the jitter
        self.inline_retry_max = inline_retry_max_seconds() if inline_retry_max is None else inline_retry_max

    def _jittered(self, delay: float) -> float:
        return delay * (1 + JITTER_FRACTION * self.rng())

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
            self._record(group_id, source, dest, "skipped", None, 0, "connector not configured")
            return False
        attempt, error, retry_later = 0, None, False
        retry_after: float | None = None
        waited = 0.0
        while attempt < self.max_attempts:
            attempt += 1
            retry_after = None
            try:
                remote_id = conn.send(dest.channel_id, out)
                if remote_id:
                    self.store.link(group_id, dest, remote_id)
                self._record(group_id, source, dest, "delivered", remote_id or None, attempt)
                return True
            except DeliveryError as e:
                error = str(e)
                retry_later = e.retryable
                if not e.retryable:
                    break
                retry_after = e.retry_after
            except requests.ConnectionError as e:  # never reached the platform (incl. connect timeouts): safe to retry
                error = f"{type(e).__name__}: {e}"
                retry_later = True
            except Exception as e:  # noqa: BLE001 - read timeouts, bad responses: the post may have landed, don't repeat
                error = f"{type(e).__name__}: {e}"
                break
            if attempt >= self.max_attempts:
                break
            if retry_after is not None:
                if waited + retry_after > self.inline_retry_max:
                    break  # the platform wants a longer pause than we may block for: let the retry queue wait
                delay = min(self._jittered(retry_after), self.inline_retry_max - waited)  # jitter within budget
            else:
                delay = self._jittered(2 ** (attempt - 1))
            self.sleep(delay)
            waited += delay
        log.warning("Delivery to %s:%s failed after %d attempt(s): %s", dest.platform, dest.channel_id, attempt, error)
        if retry_later and self.retry_queue:
            delay = max(RETRY_BASE_DELAY, retry_after) if retry_after is not None else RETRY_BASE_DELAY
            self.store.enqueue_retry(group_id, source, dest, asdict(out), error or "", self._jittered(delay),
                                     config.env_int("SYNCBRIDGE_RETRY_HOURS", 24) * 3600)
            self._record(group_id, source, dest, "queued", None, attempt, error)
        else:
            self._record(group_id, source, dest, "failed", None, attempt, error)
        return False

    def process_retries(self, now: float | None = None) -> int:
        """Retry queued deliveries that are due. Returns how many were delivered."""
        now = now or time.time()
        delivered = 0
        for item in self.store.due_retries(now):
            if not self.store.renew_retry(item["id"]):  # lease ran out mid-batch and another instance took it
                continue
            dest = ChannelRef(Platform(item["platform"]), item["channel_id"])
            source = Platform(item["source_platform"])
            if now >= item["expires_at"]:
                self.store.delete_retry(item["id"])
                self._record(item["group_id"], source, dest, "expired", None, item["attempts"],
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
                    self._record(item["group_id"], source, dest, "failed", None, attempts, str(e))
                else:
                    # Retry-After is a lower bound, never a reason to drop the backoff: a platform answering
                    # "503, Retry-After: 0" for hours must not be hammered on every pass.
                    hint = e.retry_after if isinstance(e, DeliveryError) else None
                    delay = max(hint or 0.0, min(RETRY_BASE_DELAY * (2 ** attempts), RETRY_MAX_DELAY))
                    self.store.reschedule_retry(item["id"], attempts, now + self._jittered(delay), str(e))
                continue
            except Exception as e:  # noqa: BLE001 - ambiguous outcome: never re-send, drop the queued copy
                self.store.delete_retry(item["id"])
                self._record(item["group_id"], source, dest, "failed", None, attempts,
                                           f"{type(e).__name__}: {e}")
                continue
            if remote_id:
                self.store.link(item["group_id"], dest, remote_id)
            self.store.delete_retry(item["id"])
            self._record(item["group_id"], source, dest, "delivered", remote_id or None, attempts,
                                       "delivered from retry queue")
            delivered += 1
        return delivered

    def _record(self, group_id: str, source: Platform, dest: ChannelRef, status: str, remote_id: str | None,
                attempts: int, error: str | None = None) -> None:
        """Every delivery outcome goes through here: the delivery log plus a Prometheus counter."""
        from esyncbridge_agents import metrics

        self.store.record_delivery(group_id, source, dest, status, remote_id, attempts, error)
        metrics.inc("syncbridge_deliveries_total", "Message deliveries by destination platform and outcome",
                    platform=str(dest.platform), status=status)

    def register_followups(self) -> None:
        """Make this engine the process's poster for durable node follow-ups (no-op unless nodes are enabled)."""
        from esyncbridge_agents import nodes

        if nodes.enabled() and nodes.followup_handler() != self.post_followup:
            nodes.set_followup_handler(self.post_followup)

    def post_followup(self, task: dict, reply_to: dict) -> bool:
        """Post a finished node task's result where it was requested (called by NodeRegistry.deliver_followups)."""
        from .agents import format_task_result

        platform = Platform(reply_to["platform"])
        out = OutboundMessage(text=format_task_result(task), author=reply_to.get("author") or "SyncBridge Agent",
                              source_label="SyncBridge Agent", thread_id=reply_to.get("thread_id"))
        return self._deliver(reply_to["group_id"], platform, ChannelRef(platform, reply_to["channel_id"]), out)

    def _answer_with_agent(self, msg: CanonicalMessage, group_id: str, author: str) -> HandleResult:
        """Agent replies go back to the asking channel only; they are never bridged elsewhere."""
        dest = msg.source
        threaded = msg.platform in (Platform.SLACK, Platform.WEBEX)
        thread = (msg.thread_id or msg.message_id) if threaded else msg.thread_id

        def post(text: str) -> bool:
            out = OutboundMessage(text=text, author=self.agent.name, source_label="SyncBridge Agent", thread_id=thread)
            return self._deliver(group_id, msg.platform, dest, out)

        if getattr(self.agent, "accepts_followups", False):
            # e.g. a node task result, posted when it finishes. reply_to makes that durable: it is stored with the
            # task, so any instance can post it, even after this process restarts.
            reply_to = {"group_id": group_id, "platform": str(msg.platform), "channel_id": dest.channel_id,
                        "thread_id": thread, "author": self.agent.name}
            if _accepts_reply_to(self.agent):
                self.register_followups()
                reply = self.agent.answer(msg, author, later=post, reply_to=reply_to)
            else:  # a custom agent written against the older answer(msg, author, later) signature
                reply = self.agent.answer(msg, author, later=post)
        else:
            reply = self.agent.answer(msg, author)
        self.store.audit(f"{msg.platform}:{msg.sender_id}", "agent.ask", f"{msg.platform}:{msg.channel_id}")
        ok = post(reply)
        return HandleResult("agent", delivered=[dest] if ok else [], failed=[] if ok else [dest])
