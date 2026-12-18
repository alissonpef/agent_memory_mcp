"""SQLite connection, PRAGMAs, migrations and transactions.

One ``Database`` object owns one connection, guarded by a re-entrant lock so the daemon's
threads (watcher, embed worker, HTTP handlers) can share it. The degraded MCP shim opens the
same file with ``read_only=True`` (``mode=ro``), which is safe next to a writer thanks to WAL.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from memkeep.timeutil import to_iso, utcnow

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
SCHEMA_SQL = Path(__file__).resolve().parent / "schema.sql"
_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
MMAP_BYTES = 256 * 1024 * 1024
_PRAGMA_LINE = re.compile(r"^\s*PRAGMA\s+[^;]+;\s*$", re.IGNORECASE | re.MULTILINE)

Params = Sequence[Any] | dict[str, Any]


class RowLike(Protocol):
    """What row consumers need: ``row["column"]``. Satisfied by ``sqlite3.Row`` and dicts."""

    def __getitem__(self, key: str, /) -> Any: ...


def migration_files() -> list[tuple[int, Path]]:
    out = []
    for p in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = _MIGRATION_RE.match(p.name)
        if m:
            out.append((int(m.group(1)), p))
    return out


def latest_schema_version() -> int:
    files = migration_files()
    return files[-1][0] if files else 0


class Database:
    def __init__(self, path: Path, *, read_only: bool = False) -> None:
        self.path = path
        self.read_only = read_only
        self._lock = threading.RLock()
        self._conn = self._connect()
        if not read_only:
            self.migrate()

    # ---- connection ------------------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            conn = sqlite3.connect(
                f"{self.path.resolve().as_uri()}?mode=ro",
                uri=True,
                check_same_thread=False,
                isolation_level=None,
            )
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute(f"PRAGMA mmap_size = {MMAP_BYTES}")  # reads served from the page cache
        if not self.read_only:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- migrations ------------------------------------------------------------------
    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
            ).fetchone()
            if row is None:
                return 0
            v = self._conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
            return int(v or 0)

    def migrate(self) -> int:
        """Apply pending migrations, each in its own transaction. Returns the final version."""
        with self._lock:
            current = self.schema_version()
            for version, path in migration_files():
                if version <= current:
                    continue
                body = _PRAGMA_LINE.sub("", path.read_text(encoding="utf-8"))
                script = (
                    "BEGIN IMMEDIATE;\n"
                    + body
                    + f"\nINSERT INTO schema_version(version, applied_at) "
                    f"VALUES ({version}, '{to_iso(utcnow())}');\nCOMMIT;"
                )
                try:
                    self._conn.executescript(script)
                except sqlite3.Error:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise
                current = version
            return current

    # ---- queries ---------------------------------------------------------------------
    def execute(self, sql: str, params: Params = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def executemany(self, sql: str, rows: Sequence[Params]) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.executemany(sql, rows)

    def query(self, sql: str, params: Params = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: Params = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, params).fetchone()
            return row

    def scalar(self, sql: str, params: Params = ()) -> Any:
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` … ``COMMIT``; nested calls join the outer transaction."""
        with self._lock:
            if self._conn.in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
