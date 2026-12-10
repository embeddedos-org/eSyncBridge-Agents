"""Store and NodeRegistry behaviour on every backend, including several instances sharing one database.

SQLite cases always run (two instances = two connections to one file). PostgreSQL cases run only when
TEST_DATABASE_URL=postgresql://... points at a disposable database; its tables are dropped before and after each test.
"""
import os
import sqlite3
import threading
import time
from collections import Counter

import pytest

from esyncbridge_agents import nodes
from syncbridge import db
from syncbridge.models import CanonicalMessage, ChannelRef, Platform
from syncbridge.store import Store

PG_URL = os.environ.get("TEST_DATABASE_URL", "")
TABLES = ("schema_migrations", "bridge_endpoints", "bridges", "message_links", "deliveries", "retry_queue", "audit",
          "tasks", "nodes")
PREAUTH = "join-key"
S, W = Platform.SLACK, Platform.WEBEX


def _reset_postgres() -> None:
    import psycopg

    with psycopg.connect(PG_URL, autocommit=True) as conn:
        for table in TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(
    not PG_URL, reason="set TEST_DATABASE_URL=postgresql://... to run PostgreSQL backend tests"))])
def target(request, tmp_path, monkeypatch):
    """A database location that several Store / NodeRegistry instances can open at once."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("NODE_AUTH_KEYS", PREAUTH)
    monkeypatch.setenv("NODE_AUTO_APPROVE", "true")
    monkeypatch.setenv("NODE_MAX_QUEUED", "1000")
    if request.param == "sqlite":
        yield str(tmp_path / "shared.db")
        return
    _reset_postgres()
    yield PG_URL
    _reset_postgres()


@pytest.fixture
def stores(target):
    opened = [Store(target), Store(target)]
    yield opened
    for s in opened:
        s.close()


@pytest.fixture
def registries(target):
    clock = {"t": 1_000_000.0}
    opened = [nodes.NodeRegistry(target, now=lambda: clock["t"]) for _ in range(2)]
    yield opened, clock
    for r in opened:
        r.close()


def msg(mid: str) -> CanonicalMessage:
    return CanonicalMessage(platform=S, channel_id="C1", message_id=mid, sender_id="U1", sender_name="Ada", text="x")


def race(workers: list) -> list:
    """Start all callables at the same moment on their own threads; return their results in order."""
    barrier = threading.Barrier(len(workers))
    results: list = [None] * len(workers)
    errors: list = []

    def run(i, fn):
        try:
            barrier.wait()
            results[i] = fn()
        except Exception as e:  # noqa: BLE001 - surfaced below so a failing thread fails the test
            errors.append(e)

    threads = [threading.Thread(target=run, args=(i, fn)) for i, fn in enumerate(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert not errors, errors
    return results


# ---- single instance: the full API works on the backend ----------------------------------------------------------

def test_store_api_round_trip(stores):
    store = stores[0]
    assert store.schema_version == 2
    bid = store.create_bridge("eng", [(S, "C1", "both"), (W, "R1", "receive"), (Platform.TEAMS, "T1", "send")])
    bridge = store.get_bridge(bid)
    assert bridge["name"] == "eng" and bridge["enabled"] is True
    assert [e["channel_id"] for e in bridge["endpoints"]] == ["C1", "R1", "T1"]  # insertion order
    assert store.targets_for(ChannelRef(S, "C1")) == [ChannelRef(W, "R1")]
    assert store.set_enabled(bid, False) and store.targets_for(ChannelRef(S, "C1")) == []
    assert [b["id"] for b in store.list_bridges()] == [bid]

    group = store.claim_origin(msg("m1"))
    assert group and store.claim_origin(msg("m1")) is None
    store.link(group, ChannelRef(W, "R1"), "w-1")
    store.link(group, ChannelRef(W, "R1"), "w-2")
    store.link(group, ChannelRef(W, "R1"), "w-2")  # duplicate link is ignored
    assert store.find_linked(ChannelRef(S, "C1"), "m1", ChannelRef(W, "R1")) == "w-2"  # newest copy wins
    assert store.find_linked(ChannelRef(W, "R1"), "w-1", ChannelRef(S, "C1")) == "m1"

    store.record_delivery(group, S, ChannelRef(W, "R1"), "delivered", "w-1", 1)
    store.audit("admin", "bridge.create", "id=1")
    assert store.deliveries()[0]["remote_id"] == "w-1" and store.audit_log()[0]["action"] == "bridge.create"

    store.enqueue_retry(group, S, ChannelRef(W, "R1"), {"text": "hi"}, "boom", delay=0, ttl=60)
    item = store.due_retries()[0]
    assert item["payload"] == {"text": "hi"} and store.retry_count() == 1
    store.reschedule_retry(item["id"], 1, time.time() + 3600, "again")
    assert store.due_retries() == []
    store.delete_retry(item["id"])
    assert store.retry_count() == 0

    assert store.purge_older_than(1) == 0
    assert store.delete_bridge(bid) and store.get_bridge(bid) is None and not store.delete_bridge(bid)


def test_integrity_error_is_backend_neutral_and_still_a_sqlite3_error(stores):
    with pytest.raises(db.IntegrityError):
        stores[0].create_bridge("dup", [(S, "C1", "both"), (S, "C1", "both")])
    with pytest.raises(sqlite3.IntegrityError):  # what syncbridge/app.py catches when seeding bridges
        stores[0].create_bridge("dup", [(S, "C1", "both"), (S, "C1", "both")])
    assert stores[0].list_bridges() == []  # the failed transactions rolled back


def test_node_registry_round_trip(registries):
    (reg, _), clock = registries
    token = reg.register(PREAUTH, "box", ["claude"])["token"]
    seen = []
    task = reg.submit("box", None, "fix it", "tester", on_done=seen.append)
    assert reg.poll(token)["id"] == task["id"] and reg.poll(token) is None
    done = reg.complete("box", task["id"], True, "ok", 0)
    assert done["status"] == "done" and reg.list_nodes()[0]["queued"] == 0
    clock["t"] += 25 * 3600
    reg.expire()  # purges the finished task after the retention period
    assert reg.get_task(task["id"]) is None
    for _ in range(50):
        if seen:
            break
        time.sleep(0.02)
    assert [t["id"] for t in seen] == [task["id"]]


# ---- several instances on one database -------------------------------------------------------------------------

def test_concurrent_startup_applies_each_migration_once(target):
    opened = race([lambda: Store(target) for _ in range(4)] + [lambda: nodes.NodeRegistry(target) for _ in range(2)])
    try:
        rows = opened[0]._db.query("SELECT component, version FROM schema_migrations ORDER BY component, version")
        assert [(r["component"], r["version"]) for r in rows] == [("nodes", 1), ("nodes", 2), ("syncbridge", 1), ("syncbridge", 2)]
    finally:
        for o in opened:
            o.close()


def test_message_id_claim_is_won_by_exactly_one_instance(stores):
    ids = [f"m{i}" for i in range(60)]
    results = race([lambda s=s: [m for m in ids if s.claim_origin(msg(m))] for s in stores])
    assert sorted(results[0] + results[1]) == sorted(ids)
    assert not set(results[0]) & set(results[1])


def test_retry_rows_are_claimed_by_one_instance_only(stores):
    for i in range(40):
        stores[0].enqueue_retry(f"g{i}", S, ChannelRef(W, "R1"), {"text": str(i)}, "boom", delay=0, ttl=3600)

    def worker(store):
        got = []
        while batch := store.due_retries(limit=3):
            for item in batch:
                got.append(item["id"])
                store.delete_retry(item["id"])  # "delivered"
        return got

    results = race([lambda s=s: worker(s) for s in stores])
    counts = Counter(results[0] + results[1])
    assert len(counts) == 40 and set(counts.values()) == {1}, counts
    assert stores[0].retry_count() == 0


def test_retry_claim_lease(stores):
    a, b = stores
    a.enqueue_retry("g", S, ChannelRef(W, "R1"), {"text": "t"}, "boom", delay=0, ttl=3600)
    first = a.due_retries()
    assert len(first) == 1 and b.due_retries() == []  # leased to a
    assert [r["id"] for r in a.due_retries()] == [first[0]["id"]]  # a may re-read its own claim
    a._db.execute("UPDATE retry_queue SET claimed_until = 0")  # a's lease ran out (e.g. it crashed)
    assert [r["id"] for r in b.due_retries()] == [first[0]["id"]]
    assert a.due_retries() == []  # now leased to b
    b.reschedule_retry(first[0]["id"], 1, 0, "later")  # releases the lease
    assert [r["id"] for r in a.due_retries()] == [first[0]["id"]]


def test_seeding_from_two_instances_creates_each_bridge_once(stores):
    spec = [{"name": f"b{i}", "endpoints": [{"platform": "slack", "channel_id": f"C{i}"},
                                            {"platform": "webex", "channel_id": f"R{i}"}]} for i in range(5)]
    results = race([lambda s=s: s.seed_bridges(spec) for s in stores])
    assert len(results[0]) + len(results[1]) == 5
    assert sorted(b["name"] for b in stores[0].list_bridges()) == [f"b{i}" for i in range(5)]


def test_purge_from_two_instances_at_once(stores):
    stores[0].claim_origin(msg("old"))
    stores[0].record_delivery("g", S, ChannelRef(W, "R1"), "delivered", "w", 1)
    stores[0]._db.execute("UPDATE message_links SET created_at = '2000-01-01'")
    stores[0]._db.execute("UPDATE deliveries SET created_at = '2000-01-01'")
    stores[0].claim_origin(msg("new"))
    results = race([lambda s=s: s.purge_older_than(30) for s in stores])
    assert sum(results) == 2
    assert stores[1].claim_origin(msg("new")) is None and stores[1].claim_origin(msg("old"))


def test_each_queued_task_goes_to_exactly_one_poller(registries):
    (a, b), _ = registries
    token = a.register(PREAUTH, "box", ["claude"])["token"]
    submitted = {a.submit("box", None, f"task {i}", "tester")["id"] for i in range(30)}

    def poller(reg):
        got = []
        while task := reg.poll(token):
            got.append(task["id"])
        return got

    results = race([lambda r=r: poller(r) for r in (a, b, a, b)])
    claimed = [t for r in results for t in r]
    assert sorted(claimed) == sorted(submitted)  # every task once, none twice
    assert all(a.get_task(t)["status"] == "running" for t in submitted)


def test_expiry_from_two_instances_reports_each_task_once(registries):
    (a, b), clock = registries
    a.register(PREAUTH, "box", ["claude"])
    seen = []
    ids = {a.submit("box", None, f"task {i}", "tester", on_done=seen.append)["id"] for i in range(10)}
    clock["t"] += 3600
    results = race([a.expire, b.expire, a.expire, b.expire])
    assert sum(results) == 10
    assert {a.get_task(i)["status"] for i in ids} == {"expired"}
    for _ in range(100):
        if len(seen) == 10:
            break
        time.sleep(0.02)
    assert sorted(t["id"] for t in seen) == sorted(ids)


def test_completion_on_another_instance_fires_the_submitters_callback(registries):
    (a, b), _ = registries
    token = a.register(PREAUTH, "box", ["claude"])["token"]
    seen = []
    task = a.submit("box", None, "do it", "tester", on_done=seen.append)
    assert b.poll(token)["id"] == task["id"]
    b.complete("box", task["id"], True, "done", 0)
    assert seen == [] and a.expire() == 0  # a learns about it on its periodic expire()
    for _ in range(100):
        if seen:
            break
        time.sleep(0.02)
    assert [t["status"] for t in seen] == ["done"]


def test_completion_after_another_instance_expired_the_task_is_rejected(registries):
    (a, b), clock = registries
    token = a.register(PREAUTH, "box", ["claude"])["token"]
    task = a.submit("box", None, "slow", "tester")
    assert a.poll(token)["id"] == task["id"]
    clock["t"] += 7200
    assert b.expire() == 1
    with pytest.raises(nodes.NodeError) as e:
        a.complete("box", task["id"], True, "late", 0)
    assert e.value.status == 409 and a.get_task(task["id"])["status"] == "failed"


def test_same_node_name_registered_from_two_instances(registries):
    (a, b), _ = registries

    def join(reg):
        try:
            return reg.register(PREAUTH, "box", ["claude"])["name"]
        except nodes.NodeError as e:
            return e.status

    assert sorted(race([lambda: join(a), lambda: join(b)]), key=str) == [409, "box"]


def test_queue_limit_holds_under_concurrent_submits(registries, monkeypatch):
    (a, b), _ = registries
    a.register(PREAUTH, "box", ["claude"])
    monkeypatch.setenv("NODE_MAX_QUEUED", "5")

    def submit_many(reg):
        ok = 0
        for i in range(10):
            try:
                reg.submit("box", None, f"t{i}", "tester")
                ok += 1
            except nodes.NodeError as e:
                assert e.status == 429
        return ok

    assert sum(race([lambda: submit_many(a), lambda: submit_many(b)])) == 5


# ---- SQLite: switching a new file to WAL while other connections hold the lock -----------------------------------

class _BusyOnWal:
    """Wraps a real sqlite3 connection; the first `busy` WAL pragmas fail the way a racing opener makes them fail."""

    def __init__(self, conn, busy: int, code: int = sqlite3.SQLITE_BUSY):
        self._conn, self.busy, self.code, self.wal_attempts = conn, busy, code, 0

    def execute(self, sql, *args):
        if sql.startswith("PRAGMA journal_mode"):
            self.wal_attempts += 1
            if self.wal_attempts <= self.busy:
                err = sqlite3.OperationalError("database is locked")
                err.sqlite_errorcode = self.code
                raise err
        return self._conn.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _patch_connect(monkeypatch, **kw) -> list:
    made: list = []
    real = sqlite3.connect

    def fake(*a, **k):
        made.append(_BusyOnWal(real(*a, **k), **kw))
        return made[-1]

    monkeypatch.setattr(db.sqlite3, "connect", fake)
    return made


def test_sqlite_wal_switch_waits_out_a_busy_lock(tmp_path, monkeypatch):
    made = _patch_connect(monkeypatch, busy=3)
    database = db.SqliteDatabase(str(tmp_path / "w.db"))
    try:
        assert made[0].wal_attempts == 4
        assert database.query("PRAGMA journal_mode")[0]["journal_mode"] == "wal"
    finally:
        database.close()


def test_sqlite_wal_switch_gives_up_after_the_busy_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLITE_BUSY_TIMEOUT", "0.05")
    _patch_connect(monkeypatch, busy=10_000)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        db.SqliteDatabase(str(tmp_path / "w.db"))


def test_sqlite_wal_switch_does_not_retry_other_errors(tmp_path, monkeypatch):
    made = _patch_connect(monkeypatch, busy=1, code=sqlite3.SQLITE_IOERR)
    with pytest.raises(sqlite3.OperationalError):
        db.SqliteDatabase(str(tmp_path / "w.db"))
    assert made[0].wal_attempts == 1
