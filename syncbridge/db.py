"""Small database adapter shared by `syncbridge.store.Store` and `esyncbridge_agents.nodes.NodeRegistry`.

Two backends, one API:

  * SQLite (default). One connection per store, guarded by a lock, autocommit mode. Explicit transactions use
    `BEGIN IMMEDIATE`, which takes the database write lock up front, so two processes (or two stores in one process)
    sharing a file serialize their read-then-write sections instead of racing.
  * PostgreSQL, when `DATABASE_URL=postgresql://...` is set (or a postgresql:// URL is passed as the path). Needs the
    optional extra `pip install 'esyncbridge-agents[postgres]'` (psycopg 3 + psycopg_pool), imported lazily. Each
    statement borrows a pooled autocommit connection; `transaction()` runs a real transaction on one connection.

SQL is written once in the SQLite dialect with `?` placeholders and translated for PostgreSQL. Statements that differ
between dialects use the helpers here: `insert()` instead of `cursor.lastrowid`, `rowid` for insertion order,
`skip_locked` / `for_update` for row locks (empty on SQLite, where the transaction already holds the write lock).
Use `INSERT ... ON CONFLICT DO NOTHING` (both dialects) instead of `INSERT OR IGNORE`.

Schema changes are ordered `Migration`s per component, recorded in `schema_migrations(component, version, ...)`.
`migrate()` runs them in one transaction under a lock (SQLite: BEGIN IMMEDIATE, PostgreSQL: pg_advisory_xact_lock),
so several instances starting at once apply each migration exactly once, and refuses to start when the database
was migrated by newer code.

Env: DATABASE_URL (PostgreSQL only; takes precedence over SYNCBRIDGE_DB_PATH / NODES_DB_PATH), DATABASE_POOL_SIZE
(max pooled connections per store, default 10), DATABASE_CONNECT_TIMEOUT (seconds to wait for PostgreSQL at
startup, default 30), SQLITE_BUSY_TIMEOUT (seconds to wait for another writer's lock, default 30).
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

log = logging.getLogger(__name__)

Row = dict[str, Any]
Params = Sequence[Any]

POSTGRES_SCHEMES = ("postgresql://", "postgres://")
MIGRATION_LOCK = "schema_migrations"  # one advisory lock for every component: they share schema_migrations


class IntegrityError(sqlite3.IntegrityError):
    """Constraint violation from either backend.

    Subclasses sqlite3.IntegrityError so existing `except sqlite3.IntegrityError` handlers keep working on both
    backends; new code should catch `syncbridge.db.IntegrityError`.
    """


class DatabaseConfigError(RuntimeError):
    """DATABASE_URL is malformed, psycopg is missing, or the server cannot be reached."""


class SchemaVersionError(RuntimeError):
    """The database schema is newer than this code understands (it was migrated by a newer release)."""


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def _env_bool(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def is_postgres_url(target: str) -> bool:
    return target.startswith(POSTGRES_SCHEMES)


def database_url() -> str | None:
    return (os.environ.get("DATABASE_URL") or "").strip() or None


def resolve_target(path: str) -> str:
    """Which database a store opens: ":memory:" and explicit URLs as given, else DATABASE_URL, else the file path."""
    if path == ":memory:" or is_postgres_url(path):
        return path
    url = database_url()
    if url is None:
        return path
    if not is_postgres_url(url):
        raise DatabaseConfigError("DATABASE_URL must start with postgresql:// or postgres:// "
                                  "(unset it to use SQLite via SYNCBRIDGE_DB_PATH / NODES_DB_PATH)")
    return url


def connect(path: str) -> Database:
    target = resolve_target(path)
    if is_postgres_url(target):
        return PostgresDatabase(target)
    return SqliteDatabase(target)


@lru_cache(maxsize=512)
def to_postgres_sql(sql: str) -> str:
    """`?` placeholders -> `%s`; literal `%` escaped. Our SQL never has `?` inside string literals."""
    return sql.replace("%", "%%").replace("?", "%s")


# ---- executors: run statements on one connection ------------------------------------------------------------------


class Executor:
    """Runs statements on one connection. Returned by `Database.transaction()`; `Database` itself has the same API."""

    def _run(self, sql: str, params: Params, returning_id: bool = False) -> tuple[list[Row], int]:
        raise NotImplementedError

    def execute(self, sql: str, params: Params = ()) -> int:
        """Run a statement; returns the number of affected rows."""
        return self._run(sql, params)[1]

    def query(self, sql: str, params: Params = ()) -> list[Row]:
        return self._run(sql, params)[0]

    def query_one(self, sql: str, params: Params = ()) -> Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def insert(self, sql: str, params: Params = ()) -> int:
        """Run an INSERT into a table with an `id` primary key; returns the new id."""
        rows, _ = self._run(sql, params, returning_id=True)
        return int(rows[0]["id"])

    def executemany(self, sql: str, seq: Sequence[Params]) -> int:
        return sum(self.execute(sql, p) for p in seq)


class _SqliteExecutor(Executor):
    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def _run(self, sql: str, params: Params, returning_id: bool = False) -> tuple[list[Row], int]:
        try:
            cur = self._conn.execute(sql, tuple(params))
        except sqlite3.IntegrityError as e:
            raise IntegrityError(*e.args) from e
        if returning_id:
            return [{"id": cur.lastrowid}], cur.rowcount
        if cur.description is None:
            return [], cur.rowcount
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in cur.fetchall()], cur.rowcount


class _PostgresExecutor(Executor):
    def __init__(self, conn: Any, integrity_error: type[Exception]):
        self._conn = conn
        self._integrity_error = integrity_error

    def _run(self, sql: str, params: Params, returning_id: bool = False) -> tuple[list[Row], int]:
        query = to_postgres_sql(sql) + (" RETURNING id" if returning_id else "")
        # PostgreSQL text can't hold NUL bytes (SQLite can). Node output (`find -print0`), remote error bodies and
        # the like may contain them; replace instead of failing the whole write.
        values = tuple(v.replace("\x00", "\ufffd") if isinstance(v, str) else v for v in params)
        try:
            cur = self._conn.execute(query, values)
        except self._integrity_error as e:
            raise IntegrityError(str(e)) from e
        rows = list(cur.fetchall()) if cur.description is not None else []
        return rows, cur.rowcount


# ---- migrations ---------------------------------------------------------------------------------------------------

Step = str | Callable[[Executor], None]


@dataclass(frozen=True)
class Migration:
    """One schema version. Steps are SQL strings or callables taking the transaction's Executor.

    Steps must be idempotent (CREATE ... IF NOT EXISTS, guarded ALTERs) so a database that already has the objects,
    e.g. one created before versioning existed, upgrades cleanly.
    """
    version: int
    description: str
    sqlite: Sequence[Step] = field(default_factory=tuple)
    postgres: Sequence[Step] = field(default_factory=tuple)


SCHEMA_MIGRATIONS_DDL = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    " component TEXT NOT NULL, version INTEGER NOT NULL, description TEXT, applied_at TEXT NOT NULL,"
    " PRIMARY KEY (component, version))"
)


def sqlite_add_column(table: str, column: str, decl: str) -> Callable[[Executor], None]:
    """Idempotent ALTER TABLE ADD COLUMN for SQLite (which has no ADD COLUMN IF NOT EXISTS)."""
    def step(tx: Executor) -> None:
        cols = {r["name"] for r in tx.query(f"PRAGMA table_info({table})")}
        if column not in cols:
            tx.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    return step


# ---- databases ----------------------------------------------------------------------------------------------------


class Database(Executor):
    dialect = ""
    rowid = "rowid"     # column that orders rows by insertion
    for_update = ""     # row lock for SELECTs inside a transaction (PostgreSQL only)
    skip_locked = ""    # row lock that skips rows another transaction holds (PostgreSQL only)

    @contextmanager
    def _executor(self) -> Iterator[Executor]:
        raise NotImplementedError
        yield  # pragma: no cover

    @contextmanager
    def transaction(self) -> Iterator[Executor]:
        """All statements on the yielded executor commit together, or roll back on an exception.

        Do not call the Database itself (only the yielded executor) inside the block.
        """
        raise NotImplementedError
        yield  # pragma: no cover

    def _run(self, sql: str, params: Params, returning_id: bool = False) -> tuple[list[Row], int]:
        with self._executor() as ex:
            return ex._run(sql, params, returning_id)

    def advisory_lock(self, tx: Executor, name: str) -> None:
        """Serialize a transaction against every other holder of `name` until it commits."""

    def table_exists(self, tx: Executor, table: str) -> bool:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def migrate(self, component: str, migrations: Sequence[Migration], baseline_tables: Sequence[str] = ()) -> int:
        """Apply missing migrations for `component`; returns the schema version now in place."""
        versions = [m.version for m in migrations]
        if versions != list(range(1, len(migrations) + 1)):
            raise ValueError(f"{component}: migrations must be numbered 1..N in order, got {versions}")
        latest = len(migrations)
        with self.transaction() as tx:
            self.advisory_lock(tx, MIGRATION_LOCK)
            tx.execute(SCHEMA_MIGRATIONS_DDL)
            applied = {int(r["version"]) for r in tx.query(
                "SELECT version FROM schema_migrations WHERE component = ?", (component,))}
            current = max(applied, default=0)
            if current > latest:
                raise SchemaVersionError(
                    f"The {component} database schema is version {current}, but this release only knows up to "
                    f"version {latest}. It was upgraded by a newer release; run that release (or restore a backup) "
                    f"instead of downgrading.")
            if not applied and baseline_tables and all(self.table_exists(tx, t) for t in baseline_tables):
                log.info("%s: adopting existing unversioned schema as version 1", component)
            for m in migrations:
                if m.version in applied:
                    continue
                for step in (m.sqlite if self.dialect == "sqlite" else m.postgres):
                    if callable(step):
                        step(tx)
                    else:
                        tx.execute(step)
                tx.execute("INSERT INTO schema_migrations (component, version, description, applied_at)"
                           " VALUES (?, ?, ?, ?)", (component, m.version, m.description, datetime.now(UTC).isoformat()))
                log.info("%s: applied schema migration %d (%s)", component, m.version, m.description)
        return latest


class SqliteDatabase(Database):
    dialect = "sqlite"

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        busy_timeout = _env_float("SQLITE_BUSY_TIMEOUT", 30)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=busy_timeout)
        self._conn.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._enable_wal(busy_timeout)
        self._ex = _SqliteExecutor(self._conn)

    def _enable_wal(self, busy_timeout: float) -> None:
        """Switch the file to WAL mode, retrying while another connection holds the lock.

        Changing the journal mode needs an exclusive lock, and SQLite may report SQLITE_BUSY for it straight away
        instead of calling the busy handler (when several processes or stores open a new file at once). Retry
        until the busy timeout runs out, like every other statement gets to wait.
        """
        deadline = time.monotonic() + busy_timeout
        delay = 0.005
        while True:
            try:
                self._conn.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as e:
                busy = getattr(e, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                if not busy or time.monotonic() >= deadline:
                    raise
            time.sleep(delay)
            delay = min(delay * 2, 0.1)

    @contextmanager
    def _executor(self) -> Iterator[Executor]:
        with self._lock:
            yield self._ex

    @contextmanager
    def transaction(self) -> Iterator[Executor]:
        with self._lock:
            if self._conn.in_transaction:  # nested on the same thread: join the outer transaction
                yield self._ex
                return
            # IMMEDIATE takes the write lock now (waiting up to the busy timeout), so a read-then-write inside the
            # block can't interleave with another connection's, and can't fail later with SQLITE_BUSY_SNAPSHOT.
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._ex
                self._conn.execute("COMMIT")
            except BaseException:
                # SQLite may already have rolled back (e.g. SQLITE_FULL at COMMIT); never leave the connection
                # inside a dead transaction holding the write lock, and never mask the original error.
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def table_exists(self, tx: Executor, table: str) -> bool:
        return tx.query_one("SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)) is not None

    def iterdump(self) -> Iterator[str]:
        with self._lock:
            yield from list(self._conn.iterdump())

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class PostgresDatabase(Database):
    dialect = "postgres"
    rowid = "seq"  # PostgreSQL tables that need insertion order get an explicit BIGSERIAL `seq` column
    for_update = " FOR UPDATE"
    skip_locked = " FOR UPDATE SKIP LOCKED"

    def __init__(self, url: str):
        try:
            import psycopg
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError as e:
            raise DatabaseConfigError(
                "DATABASE_URL points at PostgreSQL but psycopg is not installed. "
                "Install it with: pip install 'esyncbridge-agents[postgres]'") from e
        self._integrity_error = psycopg.IntegrityError
        timeout = _env_float("DATABASE_CONNECT_TIMEOUT", 30)
        size = max(1, int(_env_float("DATABASE_POOL_SIZE", 10)))
        conn_kwargs: dict[str, Any] = {"autocommit": True, "row_factory": dict_row}
        if _env_bool("DATABASE_DISABLE_PREPARED_STATEMENTS"):
            conn_kwargs["prepare_threshold"] = None  # needed behind transaction-pooling PgBouncer and similar
        self._pool = ConnectionPool(url, min_size=1, max_size=size, open=True, timeout=timeout,
                                    kwargs=conn_kwargs,
                                    check=ConnectionPool.check_connection, name="syncbridge")
        try:
            self._pool.wait(timeout=timeout)
        except Exception as e:
            self._pool.close()
            # Never echo the URL: it usually carries the password.
            raise DatabaseConfigError(
                f"Could not connect to the PostgreSQL server in DATABASE_URL within {timeout:g}s "
                f"({type(e).__name__})") from e

    @contextmanager
    def _executor(self) -> Iterator[Executor]:
        with self._pool.connection() as conn:
            yield _PostgresExecutor(conn, self._integrity_error)

    @contextmanager
    def transaction(self) -> Iterator[Executor]:
        with self._pool.connection() as conn, conn.transaction():
            yield _PostgresExecutor(conn, self._integrity_error)

    def advisory_lock(self, tx: Executor, name: str) -> None:
        tx.query("SELECT pg_advisory_xact_lock(?)", (zlib.crc32(name.encode()),))

    def table_exists(self, tx: Executor, table: str) -> bool:
        return tx.query_one("SELECT 1 AS x FROM information_schema.tables"
                            " WHERE table_schema = current_schema() AND table_name = ?", (table,)) is not None

    def iterdump(self) -> Iterator[str]:
        raise NotImplementedError("iterdump is only available on SQLite")

    def close(self) -> None:
        self._pool.close()
