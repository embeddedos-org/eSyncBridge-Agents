"""Store: bridges (channel mappings), message-id links, delivery log, audit log and retry queue.

SQLite by default (SYNCBRIDGE_DB_PATH); PostgreSQL when DATABASE_URL is set (see syncbridge/db.py). The schema is
versioned: MIGRATIONS below run at startup and are recorded in schema_migrations.

Privacy rule: message bodies are not written to disk, with one exception: a delivery that failed with a retryable
error waits in `retry_queue` (with its text) until it is delivered or expires after SYNCBRIDGE_RETRY_HOURS; then the
row is deleted. Set SYNCBRIDGE_RETRY_QUEUE=false to never store bodies.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from . import config, db
from .db import Migration, sqlite_add_column
from .models import CanonicalMessage, ChannelRef, Platform

DIRECTIONS = ("both", "send", "receive")  # send = only a source, receive = only a destination

# Version 1 is the schema that existed before migrations were versioned; databases created by that code are
# adopted as version 1 (every step is CREATE ... IF NOT EXISTS). Append new versions; never edit applied ones.
_SQLITE_V1 = (
    """CREATE TABLE IF NOT EXISTS bridges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant TEXT NOT NULL DEFAULT 'default',
        name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS bridge_endpoints (
        bridge_id INTEGER NOT NULL REFERENCES bridges(id) ON DELETE CASCADE,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        direction TEXT NOT NULL DEFAULT 'both',
        UNIQUE (bridge_id, platform, channel_id))""",
    "CREATE INDEX IF NOT EXISTS idx_endpoints_lookup ON bridge_endpoints(platform, channel_id)",
    """CREATE TABLE IF NOT EXISTS message_links (
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        group_id TEXT NOT NULL,
        is_origin INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (platform, channel_id, message_id))""",
    "CREATE INDEX IF NOT EXISTS idx_links_group ON message_links(group_id)",
    """CREATE TABLE IF NOT EXISTS deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id TEXT NOT NULL,
        source_platform TEXT NOT NULL,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        status TEXT NOT NULL,
        remote_id TEXT,
        attempts INTEGER NOT NULL,
        error TEXT,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS retry_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        group_id TEXT NOT NULL,
        source_platform TEXT NOT NULL,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        last_error TEXT)""",
    """CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        detail TEXT,
        created_at TEXT NOT NULL)""",
)

# Same tables for PostgreSQL. Epoch-second columns are DOUBLE PRECISION (PostgreSQL REAL is 4 bytes); tables read in
# insertion order get a `seq` column, which SQLite gets for free as rowid.
_POSTGRES_V1 = (
    """CREATE TABLE IF NOT EXISTS bridges (
        id BIGSERIAL PRIMARY KEY,
        tenant TEXT NOT NULL DEFAULT 'default',
        name TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS bridge_endpoints (
        seq BIGSERIAL,
        bridge_id BIGINT NOT NULL REFERENCES bridges(id) ON DELETE CASCADE,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        direction TEXT NOT NULL DEFAULT 'both',
        UNIQUE (bridge_id, platform, channel_id))""",
    "CREATE INDEX IF NOT EXISTS idx_endpoints_lookup ON bridge_endpoints(platform, channel_id)",
    """CREATE TABLE IF NOT EXISTS message_links (
        seq BIGSERIAL,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        group_id TEXT NOT NULL,
        is_origin INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (platform, channel_id, message_id))""",
    "CREATE INDEX IF NOT EXISTS idx_links_group ON message_links(group_id)",
    """CREATE TABLE IF NOT EXISTS deliveries (
        id BIGSERIAL PRIMARY KEY,
        group_id TEXT NOT NULL,
        source_platform TEXT NOT NULL,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        status TEXT NOT NULL,
        remote_id TEXT,
        attempts INTEGER NOT NULL,
        error TEXT,
        created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS retry_queue (
        id BIGSERIAL PRIMARY KEY,
        group_id TEXT NOT NULL,
        source_platform TEXT NOT NULL,
        platform TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        payload TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        next_attempt_at DOUBLE PRECISION NOT NULL,
        expires_at DOUBLE PRECISION NOT NULL,
        last_error TEXT)""",
    """CREATE TABLE IF NOT EXISTS audit (
        id BIGSERIAL PRIMARY KEY,
        actor TEXT NOT NULL,
        action TEXT NOT NULL,
        detail TEXT,
        created_at TEXT NOT NULL)""",
)

MIGRATIONS = (
    Migration(1, "base schema", sqlite=_SQLITE_V1, postgres=_POSTGRES_V1),
    Migration(2, "retry queue claims for multi-instance processing", sqlite=(
        sqlite_add_column("retry_queue", "claimed_by", "TEXT"),
        sqlite_add_column("retry_queue", "claimed_until", "REAL"),
        "CREATE INDEX IF NOT EXISTS idx_retry_due ON retry_queue(next_attempt_at)",
    ), postgres=(
        "ALTER TABLE retry_queue ADD COLUMN IF NOT EXISTS claimed_by TEXT",
        "ALTER TABLE retry_queue ADD COLUMN IF NOT EXISTS claimed_until DOUBLE PRECISION",
        "CREATE INDEX IF NOT EXISTS idx_retry_due ON retry_queue(next_attempt_at)",
    )),
)
COMPONENT = "syncbridge"
TABLES = ("bridges", "bridge_endpoints", "message_links", "deliveries", "retry_queue", "audit")


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Store:
    """Bridges, message links, delivery/audit log and retry queue on SQLite (default) or PostgreSQL (DATABASE_URL).

    Safe for several gateway instances sharing one database: message-id claims use a primary key plus
    ON CONFLICT DO NOTHING, retry-queue rows are leased by an atomic claim (see due_retries), bridge seeding runs
    under a lock, and purges are plain idempotent DELETEs.
    """

    def __init__(self, path: str = ":memory:"):
        self._db = db.connect(path)
        self._owner = uuid.uuid4().hex  # identifies this instance's retry-queue claims
        try:
            self.schema_version = self._db.migrate(COMPONENT, MIGRATIONS, baseline_tables=TABLES)
        except BaseException:
            self._db.close()
            raise
        rowid = self._db.rowid
        endpoints = "SELECT platform, channel_id, direction FROM bridge_endpoints WHERE bridge_id = ?"
        self._sql_endpoints = f"{endpoints} ORDER BY {rowid}"
        self._sql_find_linked = f"""
                SELECT other.message_id FROM message_links me
                JOIN message_links other ON other.group_id = me.group_id
                WHERE me.platform = ? AND me.channel_id = ? AND me.message_id = ?
                  AND other.platform = ? AND other.channel_id = ?
                ORDER BY other.is_origin ASC, other.{rowid} DESC
                LIMIT 1
                """  # noqa: S608 - rowid is a fixed column name from the adapter, never input

    def close(self) -> None:
        self._db.close()

    # ---- bridges -------------------------------------------------------------------------------------------------

    @staticmethod
    def _check_endpoints(endpoints: Sequence[tuple[Platform | str, str, str]]) -> None:
        if len(endpoints) < 2:
            raise ValueError("A bridge needs at least two endpoints")
        for platform, channel_id, direction in endpoints:
            Platform(platform)
            if direction not in DIRECTIONS:
                raise ValueError(f"direction must be one of {DIRECTIONS}")
            if not channel_id:
                raise ValueError("channel_id is required")

    @staticmethod
    def _insert_bridge(tx: db.Executor, name: str, endpoints: Sequence[tuple[Platform | str, str, str]],
                       tenant: str) -> int:
        bridge_id = tx.insert("INSERT INTO bridges (tenant, name, created_at) VALUES (?, ?, ?)", (tenant, name, _now()))
        tx.executemany(
            "INSERT INTO bridge_endpoints (bridge_id, platform, channel_id, direction) VALUES (?, ?, ?, ?)",
            [(bridge_id, str(Platform(p)), c, d) for p, c, d in endpoints],
        )
        return bridge_id

    def create_bridge(self, name: str, endpoints: Sequence[tuple[Platform | str, str, str]],
                      tenant: str = "default") -> int:
        self._check_endpoints(endpoints)
        with self._db.transaction() as tx:
            return self._insert_bridge(tx, name, endpoints, tenant)

    def seed_bridges(self, spec: list[dict]) -> list[int]:
        """Create bridges from config (SYNCBRIDGE_BRIDGES_JSON) that do not exist yet, matched by name.

        Lets free hosts without a persistent disk keep their channel mappings across restarts. The check and the
        insert share one locked transaction, so instances starting together do not seed the same bridge twice.
        """
        created = []
        for b in spec:
            with self._db.transaction() as tx:
                self._db.advisory_lock(tx, "syncbridge.seed_bridges")
                if tx.query_one("SELECT 1 AS x FROM bridges WHERE name = ?", (b.get("name"),)):
                    continue
                eps = [(e["platform"], e["channel_id"], e.get("direction", "both")) for e in b.get("endpoints", [])]
                self._check_endpoints(eps)
                created.append(self._insert_bridge(tx, b["name"], eps, "default"))
        return created

    def get_bridge(self, bridge_id: int) -> dict | None:
        row = self._db.query_one("SELECT * FROM bridges WHERE id = ?", (bridge_id,))
        if row is None:
            return None
        eps = self._db.query(self._sql_endpoints, (bridge_id,))
        return {**row, "enabled": bool(row["enabled"]), "endpoints": eps}

    def list_bridges(self) -> list[dict]:
        ids = [r["id"] for r in self._db.query("SELECT id FROM bridges ORDER BY id")]
        return [b for b in (self.get_bridge(i) for i in ids) if b]

    def set_enabled(self, bridge_id: int, enabled: bool) -> bool:
        return self._db.execute("UPDATE bridges SET enabled = ? WHERE id = ?", (int(enabled), bridge_id)) > 0

    def delete_bridge(self, bridge_id: int) -> bool:
        return self._db.execute("DELETE FROM bridges WHERE id = ?", (bridge_id,)) > 0

    def targets_for(self, source: ChannelRef) -> list[ChannelRef]:
        """Destinations for a message from `source`, across all enabled bridges it can send into."""
        rows = self._db.query(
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
        )
        return [ChannelRef(Platform(r["platform"]), r["channel_id"]) for r in rows]

    # ---- message links (dedup + loop prevention + thread mapping) -----------------------------------------------

    def claim_origin(self, msg: CanonicalMessage) -> str | None:
        """Register an inbound message. Returns a new group id, or None if this id was already seen.

        "Already seen" covers both platform webhook retries and echoes of copies SyncBridge itself posted. The
        primary key makes this atomic across instances: of two concurrent claims exactly one inserts a row.
        """
        group_id = uuid.uuid4().hex
        inserted = self._db.execute(
            "INSERT INTO message_links (platform, channel_id, message_id, group_id, is_origin, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT DO NOTHING",
            (str(msg.platform), msg.channel_id, msg.message_id, group_id, _now()),
        )
        return group_id if inserted == 1 else None

    def link(self, group_id: str, dest: ChannelRef, remote_id: str) -> None:
        self._db.execute(
            "INSERT INTO message_links (platform, channel_id, message_id, group_id, is_origin, created_at)"
            " VALUES (?, ?, ?, ?, 0, ?) ON CONFLICT DO NOTHING",
            (str(dest.platform), dest.channel_id, remote_id, group_id, _now()),
        )

    def find_linked(self, source: ChannelRef, message_id: str, dest: ChannelRef) -> str | None:
        """Given a message id on `source`, return the id of its copy (or original) on `dest`."""
        row = self._db.query_one(
            self._sql_find_linked,
            (str(source.platform), source.channel_id, message_id, str(dest.platform), dest.channel_id),
        )
        return row["message_id"] if row else None

    # ---- delivery + audit log ------------------------------------------------------------------------------------

    def record_delivery(
        self, group_id: str, source: Platform, dest: ChannelRef, status: str, remote_id: str | None,
        attempts: int, error: str | None = None,
    ) -> None:
        self._db.execute(
            "INSERT INTO deliveries (group_id, source_platform, platform, channel_id, status, remote_id, attempts,"
            " error, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (group_id, str(source), str(dest.platform), dest.channel_id, status, remote_id, attempts,
             (error or "")[:500] or None, _now()),
        )

    def deliveries(self, limit: int = 100) -> list[dict]:
        return self._db.query("SELECT * FROM deliveries ORDER BY id DESC LIMIT ?", (limit,))

    # ---- retry queue ---------------------------------------------------------------------------------------------

    def enqueue_retry(self, group_id: str, source: Platform, dest: ChannelRef, payload: dict, error: str,
                      delay: float, ttl: float) -> None:
        now = time.time()
        self._db.execute(
            "INSERT INTO retry_queue (group_id, source_platform, platform, channel_id, payload, attempts,"
            " next_attempt_at, expires_at, last_error) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (group_id, str(source), str(dest.platform), dest.channel_id, json.dumps(payload), now + delay,
             now + ttl, error[:500]),
        )

    def due_retries(self, now: float | None = None, limit: int = 50) -> list[dict]:
        """Claim and return queued deliveries that are due at `now`.

        Each returned row is leased to this Store instance for SYNCBRIDGE_RETRY_LEASE_SECONDS (default 1800) of wall
        time: other instances sharing the database skip it, so a queued delivery is never handed to two instances
        at once. The claim is taken in one transaction (SQLite: BEGIN IMMEDIATE write lock; PostgreSQL: row locks
        with SKIP LOCKED) and re-checked per row. This instance may claim its own leased rows again (e.g. after an
        exception mid-batch). reschedule_retry releases the lease; delete_retry removes the row. If an instance
        dies mid-delivery its lease expires and another instance retries the row (at-least-once).
        """
        due_at = now or time.time()
        wall = time.time()
        lease = max(1, config.env_int("SYNCBRIDGE_RETRY_LEASE_SECONDS", 1800))
        claimable = "(claimed_until IS NULL OR claimed_until < ? OR claimed_by = ?)"
        with self._db.transaction() as tx:
            candidates = tx.query(
                f"SELECT id FROM retry_queue WHERE next_attempt_at <= ? AND {claimable}"  # noqa: S608 - constant
                " ORDER BY next_attempt_at, id LIMIT ?" + self._db.skip_locked,
                (due_at, wall, self._owner, limit))
            claimed = [r["id"] for r in candidates if tx.execute(
                f"UPDATE retry_queue SET claimed_by = ?, claimed_until = ? WHERE id = ? AND {claimable}",  # noqa: S608
                (self._owner, wall + lease, r["id"], wall, self._owner)) == 1]
            if not claimed:
                return []
            marks = ",".join("?" * len(claimed))
            rows = tx.query(f"SELECT * FROM retry_queue WHERE id IN ({marks}) ORDER BY next_attempt_at, id",  # noqa: S608
                            claimed)  # only "?" placeholders are interpolated
        return [{**r, "payload": json.loads(r["payload"])} for r in rows]

    def renew_retry(self, retry_id: int) -> bool:
        """Extend this instance's lease on a claimed row just before sending it. False = the lease expired and
        another instance took the row over, so this instance must not send it (it would be a duplicate)."""
        lease = max(1, config.env_int("SYNCBRIDGE_RETRY_LEASE_SECONDS", 1800))
        return self._db.execute("UPDATE retry_queue SET claimed_until = ? WHERE id = ? AND claimed_by = ?",
                                (time.time() + lease, retry_id, self._owner)) == 1

    # Release and delete only touch a row this instance holds (or one nobody holds), so a stale instance whose
    # lease expired can't clear another instance's fresh claim.
    _MINE = "(claimed_by = ? OR claimed_by IS NULL)"

    def reschedule_retry(self, retry_id: int, attempts: int, next_attempt_at: float, error: str) -> None:
        release = f"claimed_by = NULL, claimed_until = NULL WHERE id = ? AND {self._MINE}"
        self._db.execute("UPDATE retry_queue SET attempts = ?, next_attempt_at = ?, last_error = ?, "  # noqa: S608
                         + release,  # constants only
                         (attempts, next_attempt_at, error[:500], retry_id, self._owner))

    def delete_retry(self, retry_id: int) -> None:
        self._db.execute(f"DELETE FROM retry_queue WHERE id = ? AND {self._MINE}",  # noqa: S608 - constant
                         (retry_id, self._owner))

    def retry_count(self) -> int:
        row = self._db.query_one("SELECT COUNT(*) AS n FROM retry_queue")
        return int(row["n"]) if row else 0

    def audit(self, actor: str, action: str, detail: str | None = None) -> None:
        self._db.execute(
            "INSERT INTO audit (actor, action, detail, created_at) VALUES (?, ?, ?, ?)",
            (actor, action, (detail or "")[:1000] or None, _now()),
        )

    def audit_log(self, limit: int = 100) -> list[dict]:
        return self._db.query("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    _last_purge = 0.0

    def maybe_purge(self, days: int, interval: float = 3600, force: bool = False) -> int:
        """Purge old rows at most once per `interval` seconds (called after background work)."""
        now = time.time()
        if not force and now - self._last_purge < interval:
            return 0
        self._last_purge = now
        return self.purge_older_than(days)

    def purge_older_than(self, days: int) -> int:
        """Delete expired metadata. Plain DELETEs by cutoff: safe to run from several instances at once."""
        days = max(1, int(days))  # 0 or negative would wipe the dedup links and cause re-delivery
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        n = 0
        for table in ("message_links", "deliveries", "audit"):
            sql = f"DELETE FROM {table} WHERE created_at < ?"  # noqa: S608 - table is from the constant tuple above
            n += self._db.execute(sql, (cutoff,))
        return n
