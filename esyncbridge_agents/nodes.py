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

Env (gateway side): NODES_ENABLED, NODES_DB_PATH (default nodes.db), NODE_AUTH_KEYS, NODE_AUTO_APPROVE,
NODE_TASK_TTL (seconds a task may wait for its node, default 600), NODE_RUNNING_TIMEOUT (seconds a node may take
to report, default 3600), NODE_MAX_QUEUED (per node, default 20), NODE_TASK_RETENTION_HOURS (default 24).

Privacy: tasks hold prompts and outputs. They are deleted NODE_TASK_RETENTION_HOURS after they finish.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable

from . import config

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
RUNNER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
ONLINE_SECONDS = 90
MAX_PROMPT = 20_000
MAX_OUTPUT = 100_000
FINAL = ("done", "failed", "expired", "cancelled")

OnDone = Callable[[dict], None]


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


class NodeRegistry:
    def __init__(self, path: str = ":memory:", now: Callable[[], float] = time.time):
        self.now = now
        self._lock = threading.RLock()
        self._callbacks: dict[str, list[OnDone]] = {}
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS nodes (
                name TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                runners TEXT NOT NULL, hostname TEXT, created REAL NOT NULL, last_seen REAL);
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY, node TEXT NOT NULL, runner TEXT NOT NULL, prompt TEXT NOT NULL,
                status TEXT NOT NULL, output TEXT, exit_code INTEGER, requested_by TEXT,
                created REAL NOT NULL, started REAL, finished REAL);
            CREATE INDEX IF NOT EXISTS tasks_node_status ON tasks(node, status, created);
        """)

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
        with self._lock:
            if self._db.execute("SELECT 1 FROM nodes WHERE name=?", (name,)).fetchone():
                raise NodeError(409, f"Node '{name}' is already registered; an admin can delete it first")
            self._db.execute(
                "INSERT INTO nodes (name, token_hash, status, runners, hostname, created) VALUES (?,?,?,?,?,?)",
                (name, _hash(token), status, json.dumps(sorted(set(runners))), (hostname or "")[:255], self.now()))
        log.info("Node %s registered (%s)", name, status)
        return {"name": name, "token": token, "status": status}

    def authenticate(self, token: str | None) -> str:
        """Node token -> node name. 401 unknown, 403 revoked, 409 waiting for approval."""
        if not token:
            raise NodeError(401, "Missing node token")
        with self._lock:
            row = self._db.execute("SELECT name, status FROM nodes WHERE token_hash=?", (_hash(token),)).fetchone()
            if row is None:
                raise NodeError(401, "Unknown node token")
            if row["status"] == "revoked":
                raise NodeError(403, "Node is revoked")
            self._db.execute("UPDATE nodes SET last_seen=? WHERE name=?", (self.now(), row["name"]))
            if row["status"] != "approved":
                raise NodeError(409, "Node is waiting for admin approval")
            return str(row["name"])

    def _node_dict(self, row: sqlite3.Row) -> dict:
        last = row["last_seen"]
        queued = self._db.execute("SELECT COUNT(*) FROM tasks WHERE node=? AND status='queued'",
                                  (row["name"],)).fetchone()[0]
        return {"name": row["name"], "status": row["status"], "runners": json.loads(row["runners"]),
                "hostname": row["hostname"], "created": row["created"], "last_seen": last,
                "online": bool(last and row["status"] == "approved" and self.now() - last <= ONLINE_SECONDS),
                "queued": queued}

    def list_nodes(self) -> list[dict]:
        self.expire()
        with self._lock:
            return [self._node_dict(r) for r in self._db.execute("SELECT * FROM nodes ORDER BY name")]

    def get_node(self, name: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM nodes WHERE name=?", (name,)).fetchone()
            return self._node_dict(row) if row else None

    def set_status(self, name: str, status: str) -> dict:
        if status not in ("approved", "revoked"):
            raise NodeError(400, "Unknown status")
        with self._lock:
            if self._db.execute("UPDATE nodes SET status=? WHERE name=?", (status, name)).rowcount == 0:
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
            if self._db.execute("DELETE FROM nodes WHERE name=?", (name,)).rowcount == 0:
                raise NodeError(404, f"Unknown node '{name}'")
        log.info("Node %s deleted", name)

    # ---- tasks ---------------------------------------------------------------------------------------------------

    @staticmethod
    def _task_dict(row: sqlite3.Row) -> dict:
        return {k: row[k] for k in row.keys()}  # noqa: SIM118 - sqlite3.Row has no items()

    def submit(self, node: str, runner: str | None, prompt: str, requested_by: str,
               on_done: OnDone | None = None) -> dict:
        prompt = check_prompt(prompt)
        self.expire()
        with self._lock:
            row = self._db.execute("SELECT status, runners FROM nodes WHERE name=?", (node,)).fetchone()
            if row is None:
                raise NodeError(404, f"Unknown node '{node}'")
            if row["status"] != "approved":
                raise NodeError(409, f"Node '{node}' is {row['status']}")
            runners = json.loads(row["runners"])
            runner = (runner or runners[0]).lower()
            if runner not in runners:
                raise NodeError(400, f"Node '{node}' has no runner '{runner}' (has: {', '.join(runners)})")
            queued = self._db.execute("SELECT COUNT(*) FROM tasks WHERE node=? AND status='queued'",
                                      (node,)).fetchone()[0]
            if queued >= _int_env("NODE_MAX_QUEUED", 20):
                raise NodeError(429, f"Node '{node}' has too many queued tasks")
            task_id = uuid.uuid4().hex
            self._db.execute(
                "INSERT INTO tasks (id, node, runner, prompt, status, requested_by, created) VALUES (?,?,?,?,?,?,?)",
                (task_id, node, runner, prompt, "queued", requested_by[:200], self.now()))
            if on_done is not None:
                self._callbacks.setdefault(task_id, []).append(on_done)
        log.info("Task %s queued for %s/%s by %s", task_id, node, runner, requested_by)
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            return self._task_dict(row) if row else None

    def next_task(self, node: str) -> dict | None:
        """Hand the oldest queued task to its node (marks it running)."""
        self.expire()
        with self._lock:
            self._db.execute("UPDATE nodes SET last_seen=? WHERE name=?", (self.now(), node))
            row = self._db.execute("SELECT id FROM tasks WHERE node=? AND status='queued' ORDER BY created LIMIT 1",
                                   (node,)).fetchone()
            if row is None:
                return None
            claimed = self._db.execute("UPDATE tasks SET status='running', started=? WHERE id=? AND status='queued'",
                                       (self.now(), row["id"])).rowcount
            if not claimed:  # another worker process took it first
                return None
        return self.get_task(row["id"])

    def poll(self, token: str | None) -> dict | None:
        """Authenticate and claim in one step, so a token that was deleted or revoked mid long-poll gets nothing."""
        with self._lock:
            return self.next_task(self.authenticate(token))

    def complete(self, node: str, task_id: str, ok: bool, output: str, exit_code: int | None) -> dict:
        with self._lock:
            row = self._db.execute("SELECT node, status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None or row["node"] != node:
                raise NodeError(404, "Unknown task")
            if row["status"] != "running":
                raise NodeError(409, f"Task is {row['status']}")
            self._db.execute("UPDATE tasks SET status=?, output=?, exit_code=?, finished=? WHERE id=?",
                             ("done" if ok else "failed", str(output or "")[:MAX_OUTPUT], exit_code, self.now(),
                              task_id))
        task = self.get_task(task_id)
        assert task is not None
        self._fire([task])
        return task

    def _finish_open_tasks(self, node: str, status: str, reason: str) -> None:
        with self._lock:
            ids = [r["id"] for r in self._db.execute(
                "SELECT id FROM tasks WHERE node=? AND status IN ('queued','running')", (node,))]
            self._db.executemany("UPDATE tasks SET status=?, output=?, finished=? WHERE id=?",
                                 [(status, reason, self.now(), i) for i in ids])
        self._fire([t for t in map(self.get_task, ids) if t])

    def expire(self) -> int:
        """Expire tasks nobody picked up, fail tasks a node never reported, purge old finished tasks."""
        now = self.now()
        ttl, running = _int_env("NODE_TASK_TTL", 600), _int_env("NODE_RUNNING_TIMEOUT", 3600)
        retention = max(0, _int_env("NODE_TASK_RETENTION_HOURS", 24)) * 3600
        with self._lock:
            stale = [(r["id"], "expired", "No node picked up the task in time") for r in self._db.execute(
                "SELECT id FROM tasks WHERE status='queued' AND created < ?", (now - ttl,))]
            stale += [(r["id"], "failed", "The node did not report a result in time") for r in self._db.execute(
                "SELECT id FROM tasks WHERE status='running' AND started < ?", (now - running,))]
            self._db.executemany("UPDATE tasks SET status=?, output=?, finished=? WHERE id=?",
                                 [(s, reason, now, i) for i, s, reason in stale])
            placeholders = ",".join("?" * len(FINAL))
            self._db.execute(f"DELETE FROM tasks WHERE status IN ({placeholders}) AND finished < ?",  # noqa: S608
                             (*FINAL, now - retention))  # only "?" placeholders are interpolated
        if stale:
            self._fire([t for t in (self.get_task(i) for i, _, _ in stale) if t])
        return len(stale)

    def _fire(self, finished: list[dict]) -> None:
        """Run on_done callbacks off the caller's thread (they post to chat; a node's request must not wait)."""
        for task in finished:
            with self._lock:
                callbacks = self._callbacks.pop(task["id"], [])
            for cb in callbacks:
                threading.Thread(target=self._safe, args=(cb, task), name="node-callback", daemon=True).start()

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

