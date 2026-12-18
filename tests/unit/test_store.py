from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from memkeep.models.canonical import Repo
from memkeep.store.db import SCHEMA_SQL, Database, latest_schema_version, migration_files
from memkeep.store.repo import Store


def _master(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    rows = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
        "ORDER BY type, name"
    ).fetchall()
    return [(t, n, " ".join((s or "").split())) for t, n, s in rows]


def test_schema_sql_matches_migrations(tmp_path: Path) -> None:
    db = Database(tmp_path / "m.db")
    migrated = _master(db._conn)  # the test inspects the raw connection
    db.close()
    raw = sqlite3.connect(tmp_path / "s.db")
    raw.executescript(SCHEMA_SQL.read_text(encoding="utf-8"))
    from_schema = _master(raw)
    raw.close()
    # schema_version rows differ, the DDL must not
    assert migrated == from_schema
    assert len([m for m in migrated if m[0] == "table" and "_fts" not in m[1]]) >= 18


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    db = Database(path)
    assert db.schema_version() == latest_schema_version() == migration_files()[-1][0]
    db.close()
    db2 = Database(path)
    assert db2.migrate() == latest_schema_version()
    assert db2.scalar("SELECT COUNT(*) FROM schema_version") == len(migration_files())
    assert db2.scalar("PRAGMA journal_mode") == "wal"
    assert db2.scalar("PRAGMA foreign_keys") == 1
    db2.close()


def test_read_only_connection_rejects_writes(tmp_path: Path) -> None:
    path = tmp_path / "ro.db"
    Database(path).close()
    ro = Database(path, read_only=True)
    assert ro.schema_version() == latest_schema_version()
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO tombstones(kind, key, created_at) VALUES ('repo','x','t')")
    ro.close()


def test_tx_rolls_back_on_error(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.db")
    with pytest.raises(RuntimeError), db.tx():
        db.execute("INSERT INTO tombstones(kind, key, created_at) VALUES ('repo','a','t')")
        with db.tx():  # nested joins the outer transaction
            db.execute("INSERT INTO tombstones(kind, key, created_at) VALUES ('repo','b','t')")
        raise RuntimeError("boom")
    assert db.scalar("SELECT COUNT(*) FROM tombstones") == 0


def test_confidential_repo_cannot_allow_cloud(tmp_path: Path) -> None:
    store = Store(Database(tmp_path / "c.db"))
    store.upsert_repo(Repo(repo_id="git:1", name="r"))
    with pytest.raises(sqlite3.IntegrityError):
        store.update_repo_flags("git:1", allow_cloud_llm=True)
    store.update_repo_flags("git:1", is_confidential=False)
    store.update_repo_flags("git:1", allow_cloud_llm=True)
    repo = store.get_repo("git:1")
    assert repo is not None and repo.allow_cloud_llm and not repo.is_confidential


def _session(store: Store, sid: str = "codex:s1", repo: str | None = "git:1") -> None:
    store.upsert_session(
        {
            "session_id": sid,
            "native_session_id": sid.split(":", 1)[1],
            "agent": "codex",
            "started_at": "2026-01-01T00:00:00.000Z",
            "ended_at": "2026-01-01T01:00:00.000Z",
            "repo_id": repo,
            "format_version": "codex:jsonl",
            "branch_source": "native",
            "git_branch": "main",
        }
    )


def _chunk(cid: str, text: str, repo: str = "git:1") -> dict[str, object]:
    return {
        "chunk_id": cid,
        "session_id": "codex:s1",
        "repo_id": repo,
        "branch": "main",
        "agent": "codex",
        "ts_start": "2026-01-01T00:00:00.000Z",
        "ts_end": "2026-01-01T00:10:00.000Z",
        "message_ids": "[]",
        "title": "t",
        "text": text,
        "ident": "",
        "is_active": 1,
        "is_sidechain": 0,
        "token_estimate": 3,
        "content_sha256": cid,
    }


def test_chunks_fts_triggers_and_embed_queue(tmp_path: Path) -> None:
    store = Store(Database(tmp_path / "f.db"))
    store.upsert_repo(Repo(repo_id="git:1", name="r"))
    _session(store)
    store.insert_chunks(
        [_chunk("c1", "usar httpx como cliente"), _chunk("c2", "migrar para sqlite-vec")], "hash384"
    )
    hits = store.db.query(
        "SELECT c.chunk_id FROM chunks_fts JOIN chunks c ON c.chunk_rowid = chunks_fts.rowid "
        "WHERE chunks_fts MATCH ?",
        ('"httpx"',),
    )
    assert [h[0] for h in hits] == ["c1"]
    assert store.db.scalar("SELECT COUNT(*) FROM embed_queue") == 2
    store.delete_chunks(["c1"])
    assert (
        store.db.query("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", ('"httpx"',)) == []
    )
    assert store.db.scalar("SELECT COUNT(*) FROM embed_queue") == 1


def test_upsert_session_keeps_earliest_start_and_native_branch(tmp_path: Path) -> None:
    store = Store(Database(tmp_path / "s.db"))
    store.upsert_repo(Repo(repo_id="git:1", name="r"))
    _session(store)
    store.upsert_session(
        {
            "session_id": "codex:s1",
            "native_session_id": "s1",
            "agent": "codex",
            "started_at": "2026-01-01T00:30:00.000Z",
            "ended_at": "2026-01-01T02:00:00.000Z",
            "format_version": "codex:jsonl",
            "branch_source": "unknown",
        }
    )
    row = store.get_session("codex:s1")
    assert row is not None
    assert row["started_at"] == "2026-01-01T00:00:00.000Z"
    assert row["ended_at"] == "2026-01-01T02:00:00.000Z"
    assert (row["git_branch"], row["branch_source"], row["repo_id"]) == ("main", "native", "git:1")


def test_merge_repo_moves_rows(tmp_path: Path) -> None:
    store = Store(Database(tmp_path / "g.db"))
    store.upsert_repo(Repo(repo_id="path:1", name="r"))
    store.upsert_repo(Repo(repo_id="git:1", name="r"))
    store.add_alias("/x/r", "path:1")
    _session(store, repo="path:1")
    store.insert_chunks([_chunk("c1", "x", repo="path:1")], None)
    moved = store.merge_repo("path:1", "git:1")
    assert moved == ["c1"]
    assert store.get_repo("path:1") is None
    assert store.repo_for_alias("/x/r") == "git:1"
    row = store.get_session("codex:s1")
    assert row is not None and row["repo_id"] == "git:1"


def test_counts_on_empty_db(tmp_path: Path) -> None:
    counts = Store(Database(tmp_path / "e.db")).counts()
    assert counts["sessions_main"] == 0 and counts["files_error"] == 0
