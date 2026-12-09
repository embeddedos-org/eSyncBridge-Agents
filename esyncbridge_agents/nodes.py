"""Nodes: your own machines that run coding agents (Claude Code, Codex CLI, Gemini CLI) when asked from the gateway
or from chat. The control model borrows from Tailscale:

  * Join with a pre-auth key. A node calls POST /v1/node/register with a key from NODE_AUTH_KEYS and receives its
    own node token (returned once, stored only as a SHA-256 hash). New nodes wait for admin approval unless
    NODE_AUTO_APPROVE=true.
  * Outbound only. Nodes long-poll the gateway over HTTPS: no inbound port on the node, no VPN required.
  * Admin control (full API keys): list nodes with online / last-seen, approve, revoke, delete.
  * ACLs, deny by default. Scoped API keys name the nodes they may use ("nodes": [...] in AGENT_SCOPED_KEYS); in
    chat, NODE_ACL names the channels and users that may use each node (see syncbridge/agents.py).
  * The node decides what runs: only runners it enabled locally (NODE_RUNNERS), started without a shell.

Env (gateway side): NODES_ENABLED, NODES_DB_PATH (default nodes.db; DATABASE_URL=postgresql://... uses PostgreSQL
instead, see syncbridge/db.py), NODE_AUTH_KEYS, NODE_AUTO_APPROVE,
NODE_TASK_TTL (seconds a task may wait for its node, default 600), NODE_RUNNING_TIMEOUT (seconds a node may take
to report, default 3600), NODE_MAX_QUEUED (per node, default 20), NODE_TASK_RETENTION_HOURS (default 24).

Privacy: tasks hold prompts and outputs. They are deleted NODE_TASK_RETENTION_HOURS after they finish.

Several gateway instances may share one database: a queued task is handed to exactly one poller (locked claim plus a
conditional UPDATE), state changes are conditional on the current status so expiry, completion and revocation from
different instances cannot overwrite each other, and on_done callbacks (held in the submitting process) fire when
that process's periodic expire() sees the task finished by another instance.

Chat follow-ups are durable: a task submitted with reply_to stores where its result should be posted. When it
finishes, whichever instance has a follow-up handler (set_followup_handler, registered by SyncBridge) leases it with
a conditional UPDATE and marks it sent only after the handler returns. A handler error puts it back (up to
FOLLOWUP_MAX_ATTEMPTS), and a lease left by a crashed instance expires (NODE_FOLLOWUP_LEASE_SECONDS) so another
instance posts it: results survive restarts and reach chat from any instance (at least once).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable

from syncbridge import db

from . import config

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
RUNNER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
ONLINE_SECONDS = 90
MAX_PROMPT = 20_000
MAX_OUTPUT = 100_000
FINAL = ("done", "failed", "expired", "cancelled")

OnDone = Callable[[dict], None]
FollowupHandler = Callable[[dict, dict], object]  # (finished task, reply_to) -> posts the result to chat

_FOLLOWUP_HANDLER: FollowupHandler | None = None


def set_followup_handler(handler: FollowupHandler | None) -> None:
    """Register the process-wide poster for durable chat follow-ups (SyncBridge's engine)."""
    global _FOLLOWUP_HANDLER
    _FOLLOWUP_HANDLER = handler


def followup_handler() -> FollowupHandler | None:
    return _FOLLOWUP_HANDLER


class NodeError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def enabled() -> bool:
    return config.env_bool("NODES_ENABLED")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogateescape")).hexdigest()


def _equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "surrogateescape"), b.encode("utf-8", "surrogateescape"))


def _int_env(name: str, default: int) -> int:
    try:
        return int(config.env(name, str(default)) or default)
    except ValueError:
        return default


def check_prompt(prompt: str) -> str:
    prompt = (prompt or "").strip()
    if not prompt:
        raise NodeError(400, "Prompt is empty")
    if len(prompt) > MAX_PROMPT:
        raise NodeError(400, f"Prompt is longer than {MAX_PROMPT} characters")
    if prompt.startswith("-"):  # would be parsed as a command-line option by the runner
        raise NodeError(400, "Prompt must not start with '-'")
    return prompt


COMPONENT = "nodes"
TABLES = ("nodes", "tasks")
MIGRATIONS = (
    db.Migration(1, "base schema", sqlite=(
        """CREATE TABLE IF NOT EXISTS nodes (
            name TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
            runners TEXT NOT NULL, hostname TEXT, created REAL NOT NULL, last_seen REAL)""",
        """CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, node TEXT NOT NULL, runner TEXT NOT NULL, prompt TEXT NOT NULL,
            status TEXT NOT NULL, output TEXT, exit_code INTEGER, requested_by TEXT,
            created REAL NOT NULL, started REAL, finished REAL)""",
        "CREATE INDEX IF NOT EXISTS tasks_node_status ON tasks(node, status, created)",
    ), postgres=(
        """CREATE TABLE IF NOT EXISTS nodes (
            name TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
            runners TEXT NOT NULL, hostname TEXT, created DOUBLE PRECISION NOT NULL, last_seen DOUBLE PRECISION)""",
        """CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY, node TEXT NOT NULL, runner TEXT NOT NULL, prompt TEXT NOT NULL,
            status TEXT NOT NULL, output TEXT, exit_code BIGINT, requested_by TEXT,
            created DOUBLE PRECISION NOT NULL, started DOUBLE PRECISION, finished DOUBLE PRECISION)""",
        "CREATE INDEX IF NOT EXISTS tasks_node_status ON tasks(node, status, created)",
    )),
    db.Migration(2, "durable chat follow-ups", sqlite=(
        lambda ex: _add_column(ex, "tasks", "reply_to", "TEXT"),
        lambda ex: _add_column(ex, "tasks", "followup", "TEXT"),
        lambda ex: _add_column(ex, "tasks", "followup_until", "REAL"),
        lambda ex: _add_column(ex, "tasks", "followup_attempts", "INTEGER NOT NULL DEFAULT 0"),
        "CREATE INDEX IF NOT EXISTS tasks_followup ON tasks(followup)",
    ), postgres=(
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS reply_to TEXT",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS followup TEXT",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS followup_until DOUBLE PRECISION",
        "ALTER TABLE tasks ADD COLUMN IF NOT EXISTS followup_attempts INTEGER NOT NULL DEFAULT 0",
        "CREATE INDEX IF NOT EXISTS tasks_followup ON tasks(followup)",
    )),
)
FOLLOWUP_COLUMNS = ("reply_to", "followup", "followup_until", "followup_attempts")  # internal, never in the API
FOLLOWUP_MAX_ATTEMPTS = 5
FOLLOWUP_GRACE = 86400  # finished tasks whose follow-up was never posted are kept this much longer than retention
_FOLLOWUP_DUE = "(followup='pending' OR (followup='sending' AND followup_until < ?))"
_FINISH = "UPDATE tasks SET status=?, output=?, finished=? WHERE id=? AND status=?"


def _add_column(ex: db.Executor, table: str, column: str, decl: str) -> None:
    """SQLite has no ADD COLUMN IF NOT EXISTS; keep the migration idempotent. Names are constants, not input."""
    if column not in {r["name"] for r in ex.query(f"PRAGMA table_info({table})")}:
        ex.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


class NodeRegistry:
    def __init__(self, path: str = ":memory:", now: Callable[[], float] = time.time):
        self.now = now
        self._lock = threading.RLock()
        self._callbacks: dict[str, list[OnDone]] = {}
        self._db = db.connect(path)
        try:
            self.schema_version = self._db.migrate(COMPONENT, MIGRATIONS, baseline_tables=TABLES)
        except BaseException:
            self._db.close()
            raise
        # Row-lock suffixes are fixed strings from the adapter (empty on SQLite), never input.
        self._sql_lock_node = "SELECT status, runners FROM nodes WHERE name=?" + self._db.for_update  # noqa: S608
        oldest = "SELECT id FROM tasks WHERE node=? AND status='queued' ORDER BY created, id LIMIT 1"
        self._sql_next_task = oldest + self._db.skip_locked

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---- nodes ---------------------------------------------------------------------------------------------------

    def register(self, preauth: str | None, name: str, runners: list[str], hostname: str | None = None) -> dict:
        keys = config.env_list("NODE_AUTH_KEYS")
        if not keys:
            raise NodeError(503, "No NODE_AUTH_KEYS configured")
        if not preauth or not any(_equals(preauth, k) for k in keys):
            raise NodeError(401, "Invalid pre-auth key")
        name = (name or "").strip().lower()
        if not NAME_RE.match(name):
            raise NodeError(400, "Node name must match [a-z0-9][a-z0-9-]{0,62}")
        if not isinstance(runners, list) or not runners or len(runners) > 16 \
                or not all(isinstance(r, str) and RUNNER_RE.match(r) for r in runners):
            raise NodeError(400, "runners must be a list of 1-16 names matching [a-z][a-z0-9_-]{0,31}")
        token = secrets.token_urlsafe(32)
        status = "approved" if config.env_bool("NODE_AUTO_APPROVE") else "pending"
        taken = NodeError(409, f"Node '{name}' is already registered; an admin can delete it first")
        with self._lock:
            if self._db.query_one("SELECT 1 AS x FROM nodes WHERE name=?", (name,)):
                raise taken
            try:  # the primary key settles a race with another instance registering the same name
                self._db.execute(
                    "INSERT INTO nodes (name, token_hash, status, runners, hostname, created) VALUES (?,?,?,?,?,?)",
                    (name, _hash(token), status, json.dumps(sorted(set(runners))), (hostname or "")[:255],
                     self.now()))
            except db.IntegrityError:
                raise taken from None
        log.info("Node %s registered (%s)", name, status)
        return {"name": name, "token": token, "status": status}

    def authenticate(self, token: str | None) -> str:
        """Node token -> node name. 401 unknown, 403 revoked, 409 waiting for approval."""
        if not token:
            raise NodeError(401, "Missing node token")
        with self._lock:
            row = self._db.query_one("SELECT name, status FROM nodes WHERE token_hash=?", (_hash(token),))
            if row is None:
                raise NodeError(401, "Unknown node token")
            if row["status"] == "revoked":
                raise NodeError(403, "Node is revoked")
            self._db.execute("UPDATE nodes SET last_seen=? WHERE name=?", (self.now(), row["name"]))
            if row["status"] != "approved":
                raise NodeError(409, "Node is waiting for admin approval")
            return str(row["name"])

    def _queued(self, ex: db.Executor, node: str) -> int:
        row = ex.query_one("SELECT COUNT(*) AS n FROM tasks WHERE node=? AND status='queued'", (node,))
        return int(row["n"]) if row else 0

    def _node_dict(self, row: db.Row) -> dict:
        last = row["last_seen"]
        return {"name": row["name"], "status": row["status"], "runners": json.loads(row["runners"]),
                "hostname": row["hostname"], "created": row["created"], "last_seen": last,
                "online": bool(last and row["status"] == "approved" and self.now() - last <= ONLINE_SECONDS),
                "queued": self._queued(self._db, row["name"])}

    def list_nodes(self) -> list[dict]:
        self.expire()
        with self._lock:
            return [self._node_dict(r) for r in self._db.query("SELECT * FROM nodes ORDER BY name")]

    def get_node(self, name: str) -> dict | None:
        with self._lock:
            row = self._db.query_one("SELECT * FROM nodes WHERE name=?", (name,))
            return self._node_dict(row) if row else None

    def set_status(self, name: str, status: str) -> dict:
        if status not in ("approved", "revoked"):
            raise NodeError(400, "Unknown status")
        with self._lock:
            if self._db.execute("UPDATE nodes SET status=? WHERE name=?", (status, name)) == 0:
                raise NodeError(404, f"Unknown node '{name}'")
        if status == "revoked":
            self._finish_open_tasks(name, "cancelled", "Node was revoked")
        log.info("Node %s %s", name, status)
        node = self.get_node(name)
        assert node is not None
        return node

    def delete(self, name: str) -> None:
        self._finish_open_tasks(name, "cancelled", "Node was deleted")
        with self._lock:
            if self._db.execute("DELETE FROM nodes WHERE name=?", (name,)) == 0:
                raise NodeError(404, f"Unknown node '{name}'")
        log.info("Node %s deleted", name)

    # ---- tasks ---------------------------------------------------------------------------------------------------

    @staticmethod
    def _task_dict(row: db.Row) -> dict:
        return {k: v for k, v in dict(row).items() if k not in FOLLOWUP_COLUMNS}

    def submit(self, node: str, runner: str | None, prompt: str, requested_by: str,
               on_done: OnDone | None = None, reply_to: dict | None = None) -> dict:
        """Queue a task. reply_to (JSON-serialisable) makes the chat follow-up durable; on_done is in-process only."""
        prompt = check_prompt(prompt)
        self.expire()
        with self._lock:
            # One transaction with the node row locked, so concurrent submits from several instances cannot all
            # pass the NODE_MAX_QUEUED check, and a node revoked meanwhile gets nothing.
            with self._db.transaction() as tx:
                row = tx.query_one(self._sql_lock_node, (node,))
                if row is None:
                    raise NodeError(404, f"Unknown node '{node}'")
                if row["status"] != "approved":
                    raise NodeError(409, f"Node '{node}' is {row['status']}")
                runners = json.loads(row["runners"])
                runner = (runner or runners[0]).lower()
                if runner not in runners:
                    raise NodeError(400, f"Node '{node}' has no runner '{runner}' (has: {', '.join(runners)})")
                if self._queued(tx, node) >= _int_env("NODE_MAX_QUEUED", 20):
                    raise NodeError(429, f"Node '{node}' has too many queued tasks")
                task_id = uuid.uuid4().hex
                tx.execute(
                    "INSERT INTO tasks (id, node, runner, prompt, status, requested_by, created, reply_to, followup)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (task_id, node, runner, prompt, "queued", requested_by[:200], self.now(),
                     json.dumps(reply_to) if reply_to else None, "pending" if reply_to else None))
            if on_done is not None:
                self._callbacks.setdefault(task_id, []).append(on_done)
        log.info("Task %s queued for %s/%s by %s", task_id, node, runner, requested_by)
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
            return self._task_dict(row) if row else None

    def next_task(self, node: str) -> dict | None:
        """Hand the oldest queued task to its node (marks it running).

        Exactly one poller gets each task, even across instances sharing the database: the pick runs in a
        transaction (SQLite: BEGIN IMMEDIATE write lock; PostgreSQL: FOR UPDATE SKIP LOCKED, so a second poller
        takes the next task instead of waiting), and the UPDATE only succeeds while the task is still queued.
        """
        self.expire()
        with self._lock:
            self._db.execute("UPDATE nodes SET last_seen=? WHERE name=?", (self.now(), node))
            with self._db.transaction() as tx:
                row = tx.query_one(self._sql_next_task, (node,))
                if row is None:
                    return None
                claimed = tx.execute("UPDATE tasks SET status='running', started=? WHERE id=? AND status='queued'",
                                     (self.now(), row["id"]))
            if not claimed:  # defensive: another worker took it first
                return None
        return self.get_task(row["id"])

    def poll(self, token: str | None) -> dict | None:
        """Authenticate and claim in one step, so a token that was deleted or revoked mid long-poll gets nothing."""
        with self._lock:
            return self.next_task(self.authenticate(token))

    def complete(self, node: str, task_id: str, ok: bool, output: str, exit_code: int | None) -> dict:
        with self._lock:
            row = self._db.query_one("SELECT node, status FROM tasks WHERE id=?", (task_id,))
            if row is None or row["node"] != node:
                raise NodeError(404, "Unknown task")
            if row["status"] != "running":
                raise NodeError(409, f"Task is {row['status']}")
            # Conditional on 'running': if another instance expired or cancelled it meanwhile, that result stands.
            changed = self._db.execute(
                "UPDATE tasks SET status=?, output=?, exit_code=?, finished=? WHERE id=? AND status='running'",
                ("done" if ok else "failed", str(output or "")[:MAX_OUTPUT], exit_code, self.now(), task_id))
            if not changed:
                current = self.get_task(task_id)
                raise NodeError(409, f"Task is {current['status'] if current else 'gone'}")
        task = self.get_task(task_id)
        assert task is not None
        self._fire([task])
        return task

    def _finish(self, ids: list[str], from_status: str, status: str, reason: str, now: float) -> list[str]:
        """Move tasks still in `from_status` to a final status; returns the ids this call actually changed."""
        return [i for i in ids if self._db.execute(_FINISH, (status, reason, now, i, from_status)) == 1]

    def _finish_open_tasks(self, node: str, status: str, reason: str) -> None:
        with self._lock:
            now, changed = self.now(), []
            for current in ("queued", "running"):
                ids = [r["id"] for r in self._db.query("SELECT id FROM tasks WHERE node=? AND status=?",
                                                       (node, current))]
                changed += self._finish(ids, current, status, reason, now)
        self._fire([t for t in map(self.get_task, changed) if t])

    def expire(self) -> int:
        """Expire tasks nobody picked up, fail tasks a node never reported, purge old finished tasks.

        Safe to run from several instances at once: each transition is conditional on the task's current status,
        so only one instance changes (and reports) a given task. Also fires this process's callbacks for tasks that
        another instance finished.
        """
        now = self.now()
        ttl, running = _int_env("NODE_TASK_TTL", 600), _int_env("NODE_RUNNING_TIMEOUT", 3600)
        retention = max(0, _int_env("NODE_TASK_RETENTION_HOURS", 24)) * 3600
        with self._lock:
            queued = [r["id"] for r in self._db.query(
                "SELECT id FROM tasks WHERE status='queued' AND created < ?", (now - ttl,))]
            late = [r["id"] for r in self._db.query(
                "SELECT id FROM tasks WHERE status='running' AND started < ?", (now - running,))]
            stale = self._finish(queued, "queued", "expired", "No node picked up the task in time", now)
            stale += self._finish(late, "running", "failed", "The node did not report a result in time", now)
            placeholders = ",".join("?" * len(FINAL))
            # A follow-up not posted yet (no SyncBridge instance running?) keeps its task a day longer.
            self._db.execute(f"DELETE FROM tasks WHERE status IN ({placeholders}) AND finished < ?"  # noqa: S608
                             " AND (followup IS NULL OR followup IN ('sent', 'failed') OR finished < ?)",
                             (*FINAL, now - retention, now - retention - FOLLOWUP_GRACE))  # "?" only
            waiting = [i for i in self._callbacks if i not in stale]
        if stale:
            self._fire([t for t in (self.get_task(i) for i in stale) if t])
        self._fire_finished_elsewhere(waiting)
        self.deliver_followups()  # results finished elsewhere, or before a restart
        return len(stale)

    def _fire_finished_elsewhere(self, task_ids: list[str]) -> None:
        """Callbacks live in the submitting process; another instance may have finished (or purged) the task."""
        finished, gone = [], []
        for task_id in task_ids:
            task = self.get_task(task_id)
            if task is None:
                gone.append(task_id)
            elif task["status"] in FINAL:
                finished.append(task)
        with self._lock:
            for task_id in gone:
                self._callbacks.pop(task_id, None)
        self._fire(finished)

    def _fire(self, finished: list[dict]) -> None:
        """Run on_done callbacks off the caller's thread (they post to chat; a node's request must not wait)."""
        for task in finished:
            with self._lock:
                callbacks = self._callbacks.pop(task["id"], [])
            for cb in callbacks:
                threading.Thread(target=self._safe, args=(cb, task), name="node-callback", daemon=True).start()
        if finished:
            self.deliver_followups([t["id"] for t in finished])

    def deliver_followups(self, task_ids: list[str] | None = None) -> int:
        """Post pending chat follow-ups of finished tasks; returns how many this call leased.

        Each follow-up is leased with a conditional UPDATE (followup='sending', followup_until), so concurrent
        instances and repeated sweeps never post it at the same time. It is marked 'sent' only after the handler
        returns; an exception releases it for another try. Without a handler in this process nothing is leased.
        """
        handler = _FOLLOWUP_HANDLER
        if handler is None or (task_ids is not None and not task_ids):
            return 0
        now = self.now()
        until = now + max(1, _int_env("NODE_FOLLOWUP_LEASE_SECONDS", 300))
        marks = ",".join("?" * len(FINAL))
        sql = f"SELECT * FROM tasks WHERE status IN ({marks}) AND {_FOLLOWUP_DUE}"  # noqa: S608 - constants only
        params: tuple = (*FINAL, now)
        if task_ids is not None:
            sql += " AND id IN (" + ",".join("?" * len(task_ids)) + ")"
            params += tuple(task_ids)
        bump = "followup='sending', followup_until=?, followup_attempts=followup_attempts+1"
        lease = f"UPDATE tasks SET {bump} WHERE id=? AND {_FOLLOWUP_DUE}"  # noqa: S608 - constants only
        with self._lock:
            rows = self._db.query(sql, params)  # only "?" placeholders are interpolated
            mine = [r for r in rows if self._db.execute(lease, (until, r["id"], now)) == 1]
        for row in mine:
            try:
                reply_to = json.loads(row["reply_to"] or "null")
            except ValueError:
                reply_to = None
            if not isinstance(reply_to, dict):
                log.error("Task %s has an unreadable reply_to; follow-up dropped", row["id"])
                self._settle_followup(row["id"], "failed")
                continue
            attempt = int(row["followup_attempts"] or 0) + 1
            threading.Thread(target=self._post_followup, args=(handler, self._task_dict(row), reply_to, attempt),
                             name="node-followup", daemon=True).start()
        return len(mine)

    def _post_followup(self, handler: FollowupHandler, task: dict, reply_to: dict, attempt: int) -> None:
        try:
            handler(task, reply_to)
        except Exception:
            final = attempt >= FOLLOWUP_MAX_ATTEMPTS
            log.exception("Posting the chat follow-up for task %s failed (attempt %d%s)", task.get("id"), attempt,
                          ", giving up" if final else ", will retry")
            self._settle_followup(task["id"], "failed" if final else "pending")
            return
        self._settle_followup(task["id"], "sent")

    def _settle_followup(self, task_id: str, state: str) -> None:
        try:
            with self._lock:
                self._db.execute("UPDATE tasks SET followup=?, followup_until=NULL WHERE id=? AND followup='sending'",
                                 (state, task_id))
        except Exception:  # e.g. the registry was closed while a post was in flight; the lease will expire
            log.warning("Could not record follow-up state for task %s", task_id, exc_info=True)

    @staticmethod
    def _safe(cb: OnDone, task: dict) -> None:
        try:
            cb(task)
        except Exception:
            log.exception("Node task callback failed for %s", task.get("id"))


_REGISTRY: NodeRegistry | None = None
_REGISTRY_LOCK = threading.Lock()


def registry() -> NodeRegistry:
    global _REGISTRY
    with _REGISTRY_LOCK:
        if _REGISTRY is None:
            _REGISTRY = NodeRegistry(config.env("NODES_DB_PATH", "nodes.db"))
        return _REGISTRY


def set_registry(reg: NodeRegistry | None) -> None:
    """Tests and embedders: swap the process-wide registry."""
    global _REGISTRY
    with _REGISTRY_LOCK:
        _REGISTRY = reg

