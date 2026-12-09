"""Schema migrations and the database adapter: upgrading pre-versioning SQLite files, refusing newer schemas,
transactional migrations, backend selection, and the PostgreSQL code paths against a fake driver."""
import sqlite3
import sys
from contextlib import contextmanager

import pytest

from esyncbridge_agents import nodes
from syncbridge import db, store
from syncbridge.store import Store

# The schema exactly as the code before versioned migrations created it.
LEGACY_STORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS bridges (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bridge_endpoints (bridge_id INTEGER NOT NULL REFERENCES bridges(id) ON DELETE CASCADE,
    platform TEXT NOT NULL, channel_id TEXT NOT NULL, direction TEXT NOT NULL DEFAULT 'both',
    UNIQUE (bridge_id, platform, channel_id));
CREATE INDEX IF NOT EXISTS idx_endpoints_lookup ON bridge_endpoints(platform, channel_id);
CREATE TABLE IF NOT EXISTS message_links (platform TEXT NOT NULL, channel_id TEXT NOT NULL, message_id TEXT NOT NULL,
    group_id TEXT NOT NULL, is_origin INTEGER NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY (platform, channel_id, message_id));
CREATE INDEX IF NOT EXISTS idx_links_group ON message_links(group_id);
CREATE TABLE IF NOT EXISTS deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
    source_platform TEXT NOT NULL, platform TEXT NOT NULL, channel_id TEXT NOT NULL, status TEXT NOT NULL,
    remote_id TEXT, attempts INTEGER NOT NULL, error TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS retry_queue (id INTEGER PRIMARY KEY AUTOINCREMENT, group_id TEXT NOT NULL,
    source_platform TEXT NOT NULL, platform TEXT NOT NULL, channel_id TEXT NOT NULL, payload TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL, expires_at REAL NOT NULL, last_error TEXT);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, action TEXT NOT NULL,
    detail TEXT, created_at TEXT NOT NULL);
INSERT INTO bridges (id, name, created_at) VALUES (7, 'legacy', '2025-01-01');
INSERT INTO bridge_endpoints VALUES (7, 'slack', 'C1', 'both'), (7, 'webex', 'R1', 'both');
INSERT INTO message_links VALUES ('slack', 'C1', 'm1', 'g1', 1, '2099-01-01');
INSERT INTO retry_queue (group_id, source_platform, platform, channel_id, payload, next_attempt_at, expires_at)
    VALUES ('g1', 'slack', 'webex', 'R1', '{"text": "hi"}', 0, 9999999999);
"""

LEGACY_NODES_SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (name TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
    runners TEXT NOT NULL, hostname TEXT, created REAL NOT NULL, last_seen REAL);
CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, node TEXT NOT NULL, runner TEXT NOT NULL, prompt TEXT NOT NULL,
    status TEXT NOT NULL, output TEXT, exit_code INTEGER, requested_by TEXT, created REAL NOT NULL, started REAL,
    finished REAL);
CREATE INDEX IF NOT EXISTS tasks_node_status ON tasks(node, status, created);
INSERT INTO nodes VALUES ('box', 'hash', 'approved', '["claude"]', 'h', 1.0, NULL);
"""


@pytest.fixture(autouse=True)
def no_database_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)


def make_legacy(path, script):
    conn = sqlite3.connect(path)
    conn.executescript(script)
    conn.commit()
    conn.close()


def versions(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT component, version FROM schema_migrations ORDER BY component, version").fetchall()
    finally:
        conn.close()


def test_pre_versioning_store_file_upgrades_with_data_intact(tmp_path, caplog):
    path = str(tmp_path / "old.db")
    make_legacy(path, LEGACY_STORE_SCHEMA)
    with caplog.at_level("INFO", logger="syncbridge.db"):
        s = Store(path)
    assert "adopting existing unversioned schema" in caplog.text
    try:
        assert s.schema_version == 2
        assert s.get_bridge(7)["endpoints"] == [{"platform": "slack", "channel_id": "C1", "direction": "both"},
                                                {"platform": "webex", "channel_id": "R1", "direction": "both"}]
        assert s.claim_origin(store_msg("m1")) is None  # dedup history survived the upgrade
        assert s.due_retries()[0]["payload"] == {"text": "hi"}  # the new claim columns work on the old table
    finally:
        s.close()
    assert versions(path) == [("syncbridge", 1), ("syncbridge", 2)]
    Store(path).close()  # reopening is a no-op
    assert versions(path) == [("syncbridge", 1), ("syncbridge", 2)]


def test_pre_versioning_nodes_file_upgrades(tmp_path):
    path = str(tmp_path / "nodes.db")
    make_legacy(path, LEGACY_NODES_SCHEMA)
    reg = nodes.NodeRegistry(path)
    try:
        assert reg.schema_version == 2 and reg.get_node("box")["status"] == "approved"
        cols = {r["name"] for r in reg._db.query("PRAGMA table_info(tasks)")}  # v2 added follow-up columns
        assert {"reply_to", "followup"} <= cols
    finally:
        reg.close()
    assert versions(path) == [("nodes", 1), ("nodes", 2)]
    nodes.NodeRegistry(path).close()  # reopening is a no-op (the guarded ADD COLUMN is idempotent)
    assert versions(path) == [("nodes", 1), ("nodes", 2)]


def test_store_and_nodes_can_share_one_sqlite_file(tmp_path):
    path = str(tmp_path / "both.db")
    s, reg = Store(path), nodes.NodeRegistry(path)
    s.close()
    reg.close()
    assert versions(path) == [("nodes", 1), ("nodes", 2), ("syncbridge", 1), ("syncbridge", 2)]


def test_refuses_to_start_on_a_newer_schema(tmp_path):
    path = str(tmp_path / "new.db")
    Store(path).close()
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO schema_migrations VALUES ('syncbridge', 99, 'from the future', '2030-01-01')")
    conn.commit()
    conn.close()
    with pytest.raises(db.SchemaVersionError, match="version 99.*only knows up to version 2"):
        Store(path)


def test_a_failing_migration_rolls_back_completely():
    database = db.connect(":memory:")
    broken = (db.Migration(1, "ok", sqlite=("CREATE TABLE a (x INTEGER)",)),
              db.Migration(2, "broken", sqlite=("CREATE TABLE b (x INTEGER)", "NOT VALID SQL")))
    with pytest.raises(sqlite3.OperationalError):
        database.migrate("demo", broken)
    assert database.query("SELECT name FROM sqlite_master WHERE name IN ('a', 'b', 'schema_migrations')") == []
    assert database.migrate("demo", broken[:1]) == 1  # a fixed release starts cleanly
    database.close()


def test_migrations_must_be_numbered_in_order():
    database = db.connect(":memory:")
    with pytest.raises(ValueError, match="numbered 1..N"):
        database.migrate("demo", (db.Migration(2, "skipped one"),))
    database.close()


def test_sqlite_add_column_is_idempotent():
    database = db.connect(":memory:")
    database.execute("CREATE TABLE t (a INTEGER)")
    step = db.sqlite_add_column("t", "b", "TEXT")
    with database.transaction() as tx:
        step(tx)
        step(tx)
    assert [r["name"] for r in database.query("PRAGMA table_info(t)")] == ["a", "b"]
    database.close()


def test_nested_sqlite_transactions_join_the_outer_one():
    database = db.connect(":memory:")
    database.execute("CREATE TABLE t (a INTEGER)")
    with pytest.raises(RuntimeError), database.transaction() as outer:
        outer.execute("INSERT INTO t VALUES (1)")
        with database.transaction() as inner:
            inner.execute("INSERT INTO t VALUES (2)")
        raise RuntimeError("abort")
    assert database.query("SELECT a FROM t") == []
    database.close()


# ---- backend selection -------------------------------------------------------------------------------------------

def test_backend_selection(monkeypatch, tmp_path):
    assert db.resolve_target("file.db") == "file.db"
    monkeypatch.setenv("DATABASE_URL", "postgresql://u@h/d")
    assert db.resolve_target("file.db") == "postgresql://u@h/d"  # DATABASE_URL wins over the *_DB_PATH default
    assert db.resolve_target(":memory:") == ":memory:"  # tests and embedders keep their private database
    assert db.resolve_target("postgres://x/y") == "postgres://x/y"
    monkeypatch.setenv("DATABASE_URL", "mysql://u@h/d")
    with pytest.raises(db.DatabaseConfigError, match="postgresql://"):
        Store(str(tmp_path / "x.db"))


def test_clear_error_when_psycopg_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)  # makes `import psycopg` raise ImportError
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:pw@localhost/d")
    with pytest.raises(db.DatabaseConfigError, match=r"pip install 'esyncbridge-agents\[postgres\]'"):
        Store("syncbridge.db")
    with pytest.raises(db.DatabaseConfigError, match="psycopg is not installed"):
        nodes.NodeRegistry("nodes.db")


def test_unreachable_postgres_fails_fast_without_leaking_the_password(monkeypatch):
    pytest.importorskip("psycopg_pool")
    monkeypatch.setenv("DATABASE_CONNECT_TIMEOUT", "1")
    with pytest.raises(db.DatabaseConfigError) as e:
        db.connect("postgresql://user:hunter2@127.0.0.1:1/none?connect_timeout=1")
    assert "hunter2" not in str(e.value) and "Could not connect" in str(e.value)


def test_postgres_sql_translation():
    assert db.to_postgres_sql("SELECT * FROM t WHERE a = ? AND b LIKE '5%'") == \
        "SELECT * FROM t WHERE a = %s AND b LIKE '5%%'"


# ---- PostgreSQL code paths against a fake driver (statement shapes only; real PostgreSQL runs in CI) -------------

class FakePgError(Exception):
    pass


class FakeCursor:
    def __init__(self, rows, description=True, rowcount=1):
        self._rows, self.description, self.rowcount = rows, (description or None), rowcount

    def fetchall(self):
        return self._rows


class FakeConn:
    def __init__(self, log, responses):
        self.log, self.responses = log, responses

    def execute(self, query, params):
        self.log.append((query, params))
        for needle, result in self.responses:
            if needle in query:
                if isinstance(result, Exception):
                    raise result
                return result
        return FakeCursor([], description=False, rowcount=1)

    @contextmanager
    def transaction(self):
        self.log.append(("BEGIN", ()))
        yield
        self.log.append(("COMMIT", ()))


class FakePool:
    def __init__(self, conn):
        self.conn, self.closed = conn, False

    @contextmanager
    def connection(self):
        yield self.conn

    def close(self):
        self.closed = True


def fake_postgres(responses=()):
    log: list = []
    database = db.PostgresDatabase.__new__(db.PostgresDatabase)
    database._integrity_error = FakePgError
    database._pool = FakePool(FakeConn(log, list(responses)))
    return database, log


def test_postgres_migrate_locks_then_applies_postgres_steps():
    database, log = fake_postgres([("SELECT version FROM schema_migrations", FakeCursor([{"version": 1}])),
                                   ("information_schema.tables", FakeCursor([]))])
    assert database.migrate(store.COMPONENT, store.MIGRATIONS, baseline_tables=store.TABLES) == 2
    queries = [q for q, _ in log]
    assert queries[0] == "BEGIN" and queries[-1] == "COMMIT"
    assert queries[1] == "SELECT pg_advisory_xact_lock(%s)"  # lock before touching schema_migrations
    assert queries[2].startswith("CREATE TABLE IF NOT EXISTS schema_migrations")
    assert "ALTER TABLE retry_queue ADD COLUMN IF NOT EXISTS claimed_by TEXT" in queries
    assert not any("bridges" in q for q in queries)  # version 1 was already applied
    insert_sql, insert_params = log[-2]
    assert insert_sql == ("INSERT INTO schema_migrations (component, version, description, applied_at)"
                          " VALUES (%s, %s, %s, %s)")
    assert insert_params[:2] == ("syncbridge", 2)


def test_postgres_executor_insert_rowcount_and_integrity_errors():
    database, log = fake_postgres([("RETURNING id", FakeCursor([{"id": 42}])),
                                   ("dup", FakePgError("duplicate key")),
                                   ("SELECT 1 AS x FROM information_schema", FakeCursor([{"x": 1}]))])
    assert database.insert("INSERT INTO bridges (name) VALUES (?)", ("n",)) == 42
    assert log[-1] == ("INSERT INTO bridges (name) VALUES (%s) RETURNING id", ("n",))
    assert database.execute("UPDATE t SET a = ?", (1,)) == 1
    with pytest.raises(db.IntegrityError, match="duplicate key"), database.transaction() as tx:
        tx.execute("INSERT dup")
    with database.transaction() as tx:
        assert database.table_exists(tx, "bridges")
    assert (database.rowid, database.skip_locked) == ("seq", " FOR UPDATE SKIP LOCKED")
    with pytest.raises(NotImplementedError):
        list(database.iterdump())
    database.close()
    assert database._pool.closed


def store_msg(mid):
    from syncbridge.models import CanonicalMessage, Platform

    return CanonicalMessage(platform=Platform.SLACK, channel_id="C1", message_id=mid, sender_id="U", sender_name="A",
                            text="t")


# ---- review regressions -------------------------------------------------------------------------------------------

def test_postgres_writes_replace_nul_bytes_instead_of_failing():
    """PostgreSQL text can't hold NUL; node output like `find -print0` must not lose the whole result."""
    database, log = fake_postgres()
    database.execute("UPDATE tasks SET output = ? WHERE id = ?", ("a\x00b\x00", "t1"))
    assert log[-1][1] == ("a�b�", "t1")
    database.execute("UPDATE tasks SET exit_code = ? WHERE id = ?", (3221225477, "t1"))  # non-text untouched
    assert log[-1][1] == (3221225477, "t1")


def test_postgres_node_exit_code_column_is_bigint():
    pg = "\n".join(step for m in nodes.MIGRATIONS for step in m.postgres if isinstance(step, str))
    assert "exit_code BIGINT" in pg  # Windows exit codes such as 0xC0000005 exceed INTEGER


def test_failed_sqlite_commit_never_leaves_an_open_transaction(tmp_path):
    """A COMMIT that fails (disk full, IO error; here a deferred FK) must not keep the write lock forever."""
    path = str(tmp_path / "x.db")
    database = db.connect(path)
    database.execute("PRAGMA foreign_keys = ON")
    database.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
    database.execute("CREATE TABLE child (pid INTEGER REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(sqlite3.IntegrityError), database.transaction() as tx:
        tx.execute("INSERT INTO child (pid) VALUES (99)")  # only fails at COMMIT
    assert not database._conn.in_transaction
    other = db.connect(path)
    other.execute("INSERT INTO parent (id) VALUES (1)")  # would raise "database is locked" before the fix
    other.close()
    database.close()


def test_prepared_statements_can_be_disabled_for_pgbouncer(monkeypatch):
    captured = {}

    class Pool:
        def __init__(self, url, **kw):
            captured.update(kw)

        def wait(self, timeout):
            pass

        @staticmethod
        def check_connection(conn):
            pass

    fake_pool_mod = type(sys)("psycopg_pool")
    fake_pool_mod.ConnectionPool = Pool
    monkeypatch.setitem(sys.modules, "psycopg_pool", fake_pool_mod)
    pytest.importorskip("psycopg")
    db.PostgresDatabase("postgresql://u@h/d")
    assert "prepare_threshold" not in captured["kwargs"]
    monkeypatch.setenv("DATABASE_DISABLE_PREPARED_STATEMENTS", "true")
    db.PostgresDatabase("postgresql://u@h/d")
    assert captured["kwargs"]["prepare_threshold"] is None


def test_retry_lease_renewal_and_owner_checked_release(tmp_path, monkeypatch):
    """A stale instance whose lease expired must neither send nor clear another instance's fresh claim."""
    from syncbridge.models import ChannelRef, Platform

    path = str(tmp_path / "s.db")
    a, b = store.Store(path), store.Store(path)
    try:
        dest = ChannelRef(Platform.WEBEX, "R1")
        a.enqueue_retry("g", Platform.SLACK, dest, {"text": "hi"}, "boom", 0, 3600)
        rid = a.due_retries(now=10**12)[0]["id"]
        assert a.renew_retry(rid)
        monkeypatch.setenv("SYNCBRIDGE_RETRY_LEASE_SECONDS", "1")
        a._db.execute("UPDATE retry_queue SET claimed_until = 0 WHERE id = ?", (rid,))  # a's lease ran out
        assert b.due_retries(now=10**12)[0]["id"] == rid  # b takes the row over
        assert not a.renew_retry(rid)  # so a must skip it
        a.reschedule_retry(rid, 1, 0, "stale")  # and a's late release is ignored
        a.delete_retry(rid)
        row = b._db.query_one("SELECT claimed_by FROM retry_queue WHERE id = ?", (rid,))
        assert row is not None and row["claimed_by"] == b._owner
    finally:
        a.close()
        b.close()
