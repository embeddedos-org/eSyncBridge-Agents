"""SQLite store: bridges (channel mappings), message-id links, delivery log, audit log and retry queue.

Privacy rule: message bodies are not written to disk, with one exception: a delivery that failed with a retryable
error waits in `retry_queue` (with its text) until it is delivered or expires after SYNCBRIDGE_RETRY_HOURS; then the
row is deleted. Set SYNCBRIDGE_RETRY_QUEUE=false to never store bodies.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from .models import CanonicalMessage, ChannelRef, Platform

DIRECTIONS = ("both", "send", "receive")  # send = only a source, receive = only a destination

SCHEMA = """
CREATE TABLE IF NOT EXISTS bridges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bridge_endpoints (
    bridge_id INTEGER NOT NULL REFERENCES bridges(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    direction TEXT NOT NULL DEFAULT 'both',
    UNIQUE (bridge_id, platform, channel_id)
);
CREATE INDEX IF NOT EXISTS idx_endpoints_lookup ON bridge_endpoints(platform, channel_id);
CREATE TABLE IF NOT EXISTS message_links (
    platform TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    group_id TEXT NOT NULL,
    is_origin INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (platform, channel_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_links_group ON message_links(group_id);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    source_platform TEXT NOT NULL,
    platform TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    status TEXT NOT NULL,
    remote_id TEXT,
    attempts INTEGER NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS retry_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    source_platform TEXT NOT NULL,
    platform TEXT NOT NULL,
    channel_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Store:
    def __init__(self, path: str = ":memory:"):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- bridges -------------------------------------------------------------------------------------------------

    def create_bridge(self, name: str, endpoints: Sequence[tuple[Platform | str, str, str]],
                      tenant: str = "default") -> int:
        if len(endpoints) < 2:
            raise ValueError("A bridge needs at least two endpoints")
        for platform, channel_id, direction in endpoints:
            Platform(platform)
            if direction not in DIRECTIONS:
                raise ValueError(f"direction must be one of {DIRECTIONS}")
            if not channel_id:
                raise ValueError("channel_id is required")
        with self._lock:
            self._db.execute("BEGIN")
            try:
                cur = self._db.execute(
                    "INSERT INTO bridges (tenant, name, created_at) VALUES (?, ?, ?)", (tenant, name, _now())
                )
                bridge_id = int(cur.lastrowid or 0)
                self._db.executemany(
                    "INSERT INTO bridge_endpoints (bridge_id, platform, channel_id, direction) VALUES (?, ?, ?, ?)",
                    [(bridge_id, str(Platform(p)), c, d) for p, c, d in endpoints],
                )
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return bridge_id

    def seed_bridges(self, spec: list[dict]) -> list[int]:
        """Create bridges from config (SYNCBRIDGE_BRIDGES_JSON) that do not exist yet, matched by name.

        Lets free hosts without a persistent disk keep their channel mappings across restarts.
        """
        created = []
        with self._lock:
            existing = {r["name"] for r in self._db.execute("SELECT name FROM bridges").fetchall()}
        for b in spec:
            if b.get("name") in existing:
                continue
            eps = [(e["platform"], e["channel_id"], e.get("direction", "both")) for e in b.get("endpoints", [])]
            created.append(self.create_bridge(b["name"], eps))
        return created

    def get_bridge(self, bridge_id: int) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM bridges WHERE id = ?", (bridge_id,)).fetchone()
            if row is None:
                return None
            eps = self._db.execute(
                "SELECT platform, channel_id, direction FROM bridge_endpoints WHERE bridge_id = ? ORDER BY rowid",
                (bridge_id,),
            ).fetchall()
        return {**dict(row), "enabled": bool(row["enabled"]), "endpoints": [dict(e) for e in eps]}

    def list_bridges(self) -> list[dict]:
        with self._lock:
            ids = [r["id"] for r in self._db.execute("SELECT id FROM bridges ORDER BY id").fetchall()]
        return [b for b in (self.get_bridge(i) for i in ids) if b]

    def set_enabled(self, bridge_id: int, enabled: bool) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE bridges SET enabled = ? WHERE id = ?", (int(enabled), bridge_id))
        return cur.rowcount > 0

    def delete_bridge(self, bridge_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM bridges WHERE id = ?", (bridge_id,))
        return cur.rowcount > 0

    def targets_for(self, source: ChannelRef) -> list[ChannelRef]:
        """Destinations for a message from `source`, across all enabled bridges it can send into."""
        with self._lock:
            rows = self._db.execute(
                """
                SELECT DISTINCT dst.platform, dst.channel_id
                FROM bridge_endpoints src
                JOIN bridges b ON b.id = src.bridge_id AND b.enabled = 1
                JOIN bridge_endpoints dst ON dst.bridge_id = src.bridge_id
                WHERE src.platform = ? AND src.channel_id = ? AND src.direction IN ('both', 'send')
                  AND dst.direction IN ('both', 'receive')
                  AND NOT (dst.platform = src.platform AND dst.channel_id = src.channel_id)
                ORDER BY dst.platform, dst.channel_id
                """,
                (str(source.platform), source.channel_id),
            ).fetchall()
        return [ChannelRef(Platform(r["platform"]), r["channel_id"]) for r in rows]

    # ---- message links (dedup + loop prevention + thread mapping) -----------------------------------------------

    def claim_origin(self, msg: CanonicalMessage) -> str | None:
        """Register an inbound message. Returns a new group id, or None if this id was already seen.

        "Already seen" covers both platform webhook retries and echoes of copies SyncBridge itself posted.
        """
        group_id = uuid.uuid4().hex
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO message_links"
                " (platform, channel_id, message_id, group_id, is_origin, created_at)"
                " VALUES (?, ?, ?, ?, 1, ?)",
                (str(msg.platform), msg.channel_id, msg.message_id, group_id, _now()),
            )
        return group_id if cur.rowcount == 1 else None

    def link(self, group_id: str, dest: ChannelRef, remote_id: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO message_links"
                " (platform, channel_id, message_id, group_id, is_origin, created_at)"
                " VALUES (?, ?, ?, ?, 0, ?)",
                (str(dest.platform), dest.channel_id, remote_id, group_id, _now()),
            )

    def find_linked(self, source: ChannelRef, message_id: str, dest: ChannelRef) -> str | None:
        """Given a message id on `source`, return the id of its copy (or original) on `dest`."""
        with self._lock:
            row = self._db.execute(
                """
                SELECT other.message_id FROM message_links me
                JOIN message_links other ON other.group_id = me.group_id
                WHERE me.platform = ? AND me.channel_id = ? AND me.message_id = ?
                  AND other.platform = ? AND other.channel_id = ?
                ORDER BY other.is_origin ASC, other.rowid DESC
                LIMIT 1
                """,
                (str(source.platform), source.channel_id, message_id, str(dest.platform), dest.channel_id),
            ).fetchone()
        return row["message_id"] if row else None

    # ---- delivery + audit log ------------------------------------------------------------------------------------

    def record_delivery(
        self, group_id: str, source: Platform, dest: ChannelRef, status: str, remote_id: str | None,
        attempts: int, error: str | None = None,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO deliveries (group_id, source_platform, platform, channel_id, status, remote_id, attempts,"
                " error, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (group_id, str(source), str(dest.platform), dest.channel_id, status, remote_id, attempts,
                 (error or "")[:500] or None, _now()),
            )

    def deliveries(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM deliveries ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- retry queue ---------------------------------------------------------------------------------------------

    def enqueue_retry(self, group_id: str, source: Platform, dest: ChannelRef, payload: dict, error: str,
                      delay: float, ttl: float) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO retry_queue (group_id, source_platform, platform, channel_id, payload, attempts,"
                " next_attempt_at, expires_at, last_error) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (group_id, str(source), str(dest.platform), dest.channel_id, json.dumps(payload), now + delay,
                 now + ttl, error[:500]),
            )

    def due_retries(self, now: float | None = None, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM retry_queue WHERE next_attempt_at <= ? ORDER BY next_attempt_at LIMIT ?",
                (now or time.time(), limit)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def reschedule_retry(self, retry_id: int, attempts: int, next_attempt_at: float, error: str) -> None:
        with self._lock:
            self._db.execute("UPDATE retry_queue SET attempts = ?, next_attempt_at = ?, last_error = ? WHERE id = ?",
                             (attempts, next_attempt_at, error[:500], retry_id))

    def delete_retry(self, retry_id: int) -> None:
        with self._lock:
            self._db.execute("DELETE FROM retry_queue WHERE id = ?", (retry_id,))

    def retry_count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM retry_queue").fetchone()[0])

    def audit(self, actor: str, action: str, detail: str | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit (actor, action, detail, created_at) VALUES (?, ?, ?, ?)",
                (actor, action, (detail or "")[:1000] or None, _now()),
            )

    def audit_log(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    _last_purge = 0.0

    def maybe_purge(self, days: int, interval: float = 3600, force: bool = False) -> int:
        """Purge old rows at most once per `interval` seconds (called after background work)."""
        now = time.time()
        if not force and now - self._last_purge < interval:
            return 0
        self._last_purge = now
        return self.purge_older_than(days)

    def purge_older_than(self, days: int) -> int:
        days = max(1, int(days))  # 0 or negative would wipe the dedup links and cause re-delivery
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        with self._lock:
            n = 0
            for table in ("message_links", "deliveries", "audit"):
                sql = f"DELETE FROM {table} WHERE created_at < ?"  # noqa: S608 - table is from the constant tuple above
                n += self._db.execute(sql, (cutoff,)).rowcount
        return n
