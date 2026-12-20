"""Data access layer over the normative schema (PRD 5.9).

Everything that reaches these methods is already redacted; the DAO never sees raw text.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from typing import Any

from memkeep.models.canonical import Repo
from memkeep.store.db import Database
from memkeep.store.decisions import DECISION_COLUMNS, DecisionStore
from memkeep.store.repo_sql import (
    BATCH_SIZE,
    CHUNK_COLUMNS,
    MESSAGE_COLUMNS,
    STRUCTURAL_TYPES,
    CursorCommit,
    FileMeta,
    FileRow,
)
from memkeep.store.repo_sql import INSERT_CHUNKS_SQL as _INSERT_CHUNKS_SQL
from memkeep.store.repo_sql import SESSION_COLUMNS as _SESSION_COLUMNS
from memkeep.store.repo_sql import UPSERT_MESSAGES_SQL as _UPSERT_MESSAGES_SQL
from memkeep.store.repo_sql import UPSERT_SESSION_SQL as _UPSERT_SESSION_SQL
from memkeep.store.repo_sql import row_to_repo as _repo
from memkeep.store.usage import delete_token_usage_from_file, upsert_token_usage
from memkeep.timeutil import to_iso, utcnow

__all__ = [
    "CHUNK_COLUMNS",
    "DECISION_COLUMNS",
    "MESSAGE_COLUMNS",
    "STRUCTURAL_TYPES",
    "CursorCommit",
    "DecisionStore",
    "FileMeta",
    "FileRow",
    "Store",
]


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ repos
    def get_repo(self, repo_id: str) -> Repo | None:
        r = self.db.query_one("SELECT * FROM repos WHERE repo_id = ?", (repo_id,))
        return _repo(r) if r else None

    def upsert_repo(self, repo: Repo) -> None:
        self.db.execute(
            """INSERT INTO repos(repo_id, name, root_path, remote_url, is_confidential,
                                 allow_cloud_llm, created_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(repo_id) DO UPDATE SET
                 root_path = COALESCE(repos.root_path, excluded.root_path),
                 remote_url = COALESCE(excluded.remote_url, repos.remote_url)""",
            (
                repo.repo_id,
                repo.name,
                repo.root_path,
                repo.remote_url,
                int(repo.is_confidential),
                int(repo.allow_cloud_llm),
                to_iso(utcnow()),
            ),
        )

    def update_repo_flags(
        self,
        repo_id: str,
        *,
        is_confidential: bool | None = None,
        allow_cloud_llm: bool | None = None,
        name: str | None = None,
    ) -> None:
        if is_confidential is None and allow_cloud_llm is None and name is None:
            return
        self.db.execute(
            """UPDATE repos SET
                 is_confidential = COALESCE(?, is_confidential),
                 allow_cloud_llm = COALESCE(?, allow_cloud_llm),
                 name = COALESCE(?, name)
               WHERE repo_id = ?""",
            (
                int(is_confidential) if is_confidential is not None else None,
                int(allow_cloud_llm) if allow_cloud_llm is not None else None,
                name,
                repo_id,
            ),
        )

    def list_repos(self) -> list[Repo]:
        return [_repo(r) for r in self.db.query("SELECT * FROM repos ORDER BY name, repo_id")]

    def repos_by_name(self, name: str) -> list[Repo]:
        rows = self.db.query("SELECT * FROM repos WHERE lower(name) = lower(?)", (name,))
        return [_repo(r) for r in rows]

    def repo_for_alias(self, path_norm: str) -> str | None:
        v = self.db.scalar("SELECT repo_id FROM repo_aliases WHERE path_norm = ?", (path_norm,))
        return str(v) if v else None

    def aliases(self, repo_id: str | None = None) -> list[tuple[str, str]]:
        if repo_id:
            rows = self.db.query(
                "SELECT path_norm, repo_id FROM repo_aliases WHERE repo_id = ?", (repo_id,)
            )
        else:
            rows = self.db.query("SELECT path_norm, repo_id FROM repo_aliases")
        return [(r[0], r[1]) for r in rows]

    def add_alias(self, path_norm: str, repo_id: str) -> None:
        self.db.execute(
            "INSERT INTO repo_aliases(path_norm, repo_id) VALUES (?, ?) "
            "ON CONFLICT(path_norm) DO UPDATE SET repo_id = excluded.repo_id",
            (path_norm, repo_id),
        )

    def merge_repo(self, src: str, dst: str) -> list[str]:
        """Move everything of repo ``src`` into ``dst`` and drop ``src``."""
        if src == dst:
            return []
        with self.db.tx():
            moved = [
                r[0] for r in self.db.query("SELECT chunk_id FROM chunks WHERE repo_id = ?", (src,))
            ]
            self.db.execute("UPDATE repo_aliases SET repo_id = ? WHERE repo_id = ?", (dst, src))
            self.db.execute("UPDATE sessions SET repo_id = ? WHERE repo_id = ?", (dst, src))
            self.db.execute("UPDATE chunks SET repo_id = ? WHERE repo_id = ?", (dst, src))
            self.db.execute("UPDATE decisions SET repo_id = ? WHERE repo_id = ?", (dst, src))
            self.db.execute("DELETE FROM repos WHERE repo_id = ?", (src,))
        return moved

    # ------------------------------------------------------------------ ingest files
    def get_file(self, path: str) -> FileRow | None:
        r = self.db.query_one("SELECT * FROM ingest_files WHERE path = ?", (path,))
        if r is None:
            return None
        return FileRow(**{k: r[k] for k in FileRow.__dataclass_fields__})

    def upsert_file(self, meta: FileMeta) -> int:
        self.db.execute(
            """INSERT INTO ingest_files(agent, path, format, parser_version, size_bytes, mtime_ns,
                                        status, last_ingested_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET size_bytes = excluded.size_bytes,
                 mtime_ns = excluded.mtime_ns, parser_version = excluded.parser_version""",
            (
                meta.agent,
                meta.path,
                meta.fmt,
                meta.parser_version,
                meta.size,
                meta.mtime_ns,
                meta.status,
                to_iso(utcnow()),
            ),
        )
        return int(self.db.scalar("SELECT file_id FROM ingest_files WHERE path = ?", (meta.path,)))

    def commit_cursor(self, file_id: int, commit: CursorCommit) -> None:
        self.db.execute(
            """UPDATE ingest_files SET committed_offset = ?, committed_lines = ?, head_sha256 = ?,
                 tail_sha256 = ?, content_sha256 = ?, parser_version = ?, size_bytes = ?,
                 mtime_ns = ?, bad_lines = bad_lines + ?, status = ?, last_error_code = NULL,
                 last_ingested_at = ?
               WHERE file_id = ?""",
            (
                commit.offset,
                commit.lines,
                commit.head,
                commit.tail,
                commit.content_sha,
                commit.parser_version,
                commit.size,
                commit.mtime_ns,
                commit.bad_lines,
                commit.status,
                to_iso(utcnow()),
                file_id,
            ),
        )

    def reset_file(self, file_id: int) -> None:
        self.db.execute(
            "UPDATE ingest_files SET committed_offset = 0, committed_lines = 0, "
            "head_sha256 = NULL, tail_sha256 = NULL, content_sha256 = NULL, bad_lines = 0 "
            "WHERE file_id = ?",
            (file_id,),
        )

    def mark_file_error(self, path: str, code: str) -> None:
        self.db.execute(
            "UPDATE ingest_files SET status = 'error', error_count = error_count + 1, "
            "last_error_code = ?, last_ingested_at = ? WHERE path = ?",
            (code, to_iso(utcnow()), path),
        )

    def set_file_status(self, file_id: int, status: str) -> None:
        self.db.execute("UPDATE ingest_files SET status = ? WHERE file_id = ?", (status, file_id))

    # ------------------------------------------------------------------ sessions
    def session_exists(self, session_id: str) -> bool:
        return (
            self.db.query_one("SELECT 1 FROM sessions WHERE session_id = ?", (session_id,))
            is not None
        )

    def upsert_session(self, s: dict[str, Any]) -> None:
        defaults = {"branch_source": "unknown", "status": "live", "is_sidechain": 0}
        vals = [s.get(c) if s.get(c) is not None else defaults.get(c) for c in _SESSION_COLUMNS]
        self.db.execute(_UPSERT_SESSION_SQL, vals)

    def ensure_placeholder_session(
        self, session_id: str, native: str, agent: str, started_at: str
    ) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO sessions(session_id, native_session_id, agent, started_at, "
            "format_version) VALUES (?,?,?,?, 'placeholder')",
            (session_id, native, agent, started_at),
        )

    def link_session_file(self, session_id: str, file_id: int) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO session_files(session_id, file_id) VALUES (?, ?)",
            (session_id, file_id),
        )

    def set_leaf(self, session_id: str, leaf_message_id: str) -> None:
        self.db.execute(
            "UPDATE sessions SET leaf_message_id = ? WHERE session_id = ?",
            (leaf_message_id, session_id),
        )

    def get_session(self, session_id: str) -> sqlite3.Row | None:
        return self.db.query_one("SELECT * FROM sessions WHERE session_id = ?", (session_id,))

    def refresh_session_counts(self, session_id: str) -> None:
        types_json = json.dumps(list(STRUCTURAL_TYPES))
        self.db.execute(
            """UPDATE sessions SET
                 message_count = (SELECT COUNT(*) FROM messages m
                                  WHERE m.session_id = sessions.session_id
                                  AND m.raw_type NOT IN (SELECT value FROM json_each(?))),
                 active_message_count = (SELECT COUNT(*) FROM messages m
                                  WHERE m.session_id = sessions.session_id
                                  AND m.is_active_branch = 1
                                  AND m.raw_type NOT IN (SELECT value FROM json_each(?))),
                 discarded_message_count = (SELECT COUNT(*) FROM messages m
                                  WHERE m.session_id = sessions.session_id
                                  AND m.is_active_branch = 0
                                  AND m.raw_type NOT IN (SELECT value FROM json_each(?)))
               WHERE session_id = ?""",
            (types_json, types_json, types_json, session_id),
        )

    def sessions_for_file(self, file_id: int) -> list[str]:
        return [
            r[0]
            for r in self.db.query(
                "SELECT session_id FROM session_files WHERE file_id = ?", (file_id,)
            )
        ]

    # ------------------------------------------------------------------ messages
    def upsert_messages(self, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        self.db.executemany(
            _UPSERT_MESSAGES_SQL,
            [tuple(r.get(c) for c in MESSAGE_COLUMNS) for r in rows],
        )

    def delete_messages_from_file(self, file_id: int) -> None:
        self.db.execute("DELETE FROM messages WHERE source_file_id = ?", (file_id,))
        delete_token_usage_from_file(self.db, file_id)

    def upsert_token_usage(self, rows: Sequence[dict[str, Any]]) -> None:
        upsert_token_usage(self.db, rows)

    def set_active(self, ids: Iterable[str], active: bool) -> None:
        self.db.executemany(
            "UPDATE messages SET is_active_branch = ? WHERE message_id = ?",
            [(int(active), i) for i in ids],
        )

    def message_ids(self, session_id: str) -> set[str]:
        return {
            r[0]
            for r in self.db.query(
                "SELECT message_id FROM messages WHERE session_id = ?", (session_id,)
            )
        }

    def session_nodes(self, session_id: str) -> list[sqlite3.Row]:
        return self.db.query(
            """SELECT message_id, parent_id, raw_type, kind, role, is_sidechain, api_message_id,
                      tool_calls_json, tool_result_for, source_offset, source_line,
                      is_active_branch, inherited, ts
               FROM messages WHERE session_id = ? AND source_file_id IS NOT NULL
               ORDER BY source_offset, source_line""",
            (session_id,),
        )

    def drop_vanished_messages(self, message_ids: Iterable[str]) -> set[str]:
        """Detach decision-cited vanished messages and delete uncited ones."""
        ids = sorted(set(message_ids))
        sessions: set[str] = set()
        for i in range(0, len(ids), BATCH_SIZE):
            part = ids[i : i + BATCH_SIZE]
            part_json = json.dumps(part)
            sessions.update(
                r[0]
                for r in self.db.query(
                    "SELECT DISTINCT session_id FROM messages "
                    "WHERE message_id IN (SELECT value FROM json_each(?))",
                    (part_json,),
                )
            )
            cited = {
                r[0]
                for r in self.db.query(
                    "SELECT DISTINCT message_id FROM decision_evidence "
                    "WHERE message_id IN (SELECT value FROM json_each(?))",
                    (part_json,),
                )
            }
            keep = [m for m in part if m in cited]
            drop = [m for m in part if m not in cited]
            if keep:
                self.db.executemany(
                    "UPDATE messages SET is_active_branch = 0, source_file_id = NULL "
                    "WHERE message_id = ?",
                    [(m,) for m in keep],
                )
            if drop:
                self.db.executemany(
                    "DELETE FROM messages WHERE message_id = ?", [(m,) for m in drop]
                )
        return sessions

    def session_messages(
        self, session_id: str, *, active_only: bool = True, limit: int | None = None
    ) -> list[sqlite3.Row]:
        return self.db.query(
            """SELECT * FROM messages
               WHERE session_id = ? AND (? = 0 OR is_active_branch = 1)
               ORDER BY ts, source_offset, source_line LIMIT ?""",
            (session_id, 1 if active_only else 0, int(limit) if limit else -1),
        )

    def get_message(self, message_id: str) -> sqlite3.Row | None:
        return self.db.query_one("SELECT * FROM messages WHERE message_id = ?", (message_id,))

    def echo_call_ids(self, session_id: str) -> set[str]:
        """Call ids of anti-echo tool calls already stored for the session."""
        out: set[str] = set()
        for r in self.db.query(
            "SELECT tool_calls_json FROM messages WHERE session_id = ? "
            "AND tool_calls_json LIKE '%\"echo\":true%'",
            (session_id,),
        ):
            for tc in json.loads(r[0] or "[]"):
                if tc.get("call_id") and tc.get("echo"):
                    out.add(tc["call_id"])
        return out

    def insert_redaction_events(self, rows: Sequence[tuple[str | None, str, str, str]]) -> None:
        if rows:
            now = to_iso(utcnow())
            self.db.executemany(
                "INSERT INTO redaction_events(message_id, rule_id, fingerprint, field, created_at) "
                "VALUES (?,?,?,?,?)",
                [(*r, now) for r in rows],
            )

    # ------------------------------------------------------------------ chunks
    def chunk_ids_for_session(self, session_id: str) -> dict[str, int]:
        return {
            r[0]: r[1]
            for r in self.db.query(
                "SELECT chunk_id, chunk_rowid FROM chunks WHERE session_id = ?", (session_id,)
            )
        }

    def delete_chunks(self, chunk_ids: Iterable[str]) -> None:
        self.db.executemany("DELETE FROM chunks WHERE chunk_id = ?", [(c,) for c in chunk_ids])

    def insert_chunks(self, rows: Sequence[dict[str, Any]], embed_model: str | None) -> None:
        if not rows:
            return
        self.db.executemany(
            _INSERT_CHUNKS_SQL,
            [tuple(r.get(c) for c in CHUNK_COLUMNS) for r in rows],
        )
        if embed_model:
            now = to_iso(utcnow())
            self.db.executemany(
                "INSERT OR IGNORE INTO embed_queue(chunk_rowid, model, enqueued_at) "
                "SELECT chunk_rowid, ?, ? FROM chunks WHERE chunk_id = ? AND is_active = 1",
                [(embed_model, now, r["chunk_id"]) for r in rows],
            )

    def update_chunk_scope(self, session_id: str, repo_id: str | None, branch: str | None) -> None:
        self.db.execute(
            "UPDATE chunks SET repo_id = ?, branch = ? WHERE session_id = ?",
            (repo_id, branch, session_id),
        )

    # ------------------------------------------------------------------ tombstones
    def is_tombstoned(self, kind: str, key: str) -> bool:
        return (
            self.db.query_one("SELECT 1 FROM tombstones WHERE kind = ? AND key = ?", (kind, key))
            is not None
        )

    def add_tombstone(self, kind: str, key: str) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO tombstones(kind, key, created_at) VALUES (?,?,?)",
            (kind, key, to_iso(utcnow())),
        )

    # ------------------------------------------------------------------ status
    def counts(self) -> dict[str, Any]:
        q = self.db.scalar
        return {
            "files_tracked": q("SELECT COUNT(*) FROM ingest_files"),
            "files_error": q("SELECT COUNT(*) FROM ingest_files WHERE status = 'error'"),
            "sessions": q(
                "SELECT COUNT(*) FROM sessions WHERE tombstoned = 0 "
                "AND format_version != 'placeholder'"
            ),
            "sessions_main": q(
                "SELECT COUNT(*) FROM sessions WHERE tombstoned = 0 AND parent_session_id IS NULL "
                "AND format_version != 'placeholder' AND agent != 'manual'"
            ),
            "messages": q("SELECT COUNT(*) FROM messages"),
            "chunks": q("SELECT COUNT(*) FROM chunks"),
            "chunks_embedded": q("SELECT COUNT(*) FROM chunks WHERE embedded_model IS NOT NULL"),
            "embed_queue": q("SELECT COUNT(*) FROM embed_queue"),
            "decisions": q("SELECT COUNT(*) FROM decisions"),
            "last_ingest_at": q("SELECT MAX(last_ingested_at) FROM ingest_files"),
        }
