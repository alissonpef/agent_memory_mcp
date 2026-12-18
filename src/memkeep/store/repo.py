"""Data access layer over the normative schema (PRD 5.9).

Everything that reaches these methods is already redacted; the DAO never sees raw text.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from memkeep.models.canonical import Repo
from memkeep.store.db import Database
from memkeep.timeutil import to_iso, utcnow

MESSAGE_COLUMNS = (
    "message_id",
    "native_id",
    "session_id",
    "parent_id",
    "agent",
    "role",
    "kind",
    "ts",
    "text",
    "tool_calls_json",
    "tool_result_for",
    "api_message_id",
    "is_active_branch",
    "is_sidechain",
    "inherited",
    "model",
    "cwd",
    "git_branch",
    "raw_type",
    "source_file_id",
    "source_line",
    "source_offset",
    "redaction_count",
)
# columns refreshed when a message is re-ingested (is_active_branch is recomputed afterwards)
_MESSAGE_UPDATE = [c for c in MESSAGE_COLUMNS if c not in ("message_id", "session_id", "agent")]

CHUNK_COLUMNS = (
    "chunk_id",
    "session_id",
    "repo_id",
    "branch",
    "agent",
    "ts_start",
    "ts_end",
    "message_ids",
    "title",
    "text",
    "ident",
    "is_active",
    "is_sidechain",
    "token_estimate",
    "content_sha256",
    "embedded_model",
)

STRUCTURAL_TYPES = ("attachment",)


@dataclass
class FileRow:
    file_id: int
    path: str
    agent: str
    format: str
    parser_version: str
    size_bytes: int
    mtime_ns: int
    committed_offset: int
    committed_lines: int
    head_sha256: str | None
    tail_sha256: str | None
    content_sha256: str | None
    status: str
    error_count: int
    bad_lines: int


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
        sets: list[str] = []
        params: list[Any] = []
        if is_confidential is not None:
            sets.append("is_confidential = ?")
            params.append(int(is_confidential))
        if allow_cloud_llm is not None:
            sets.append("allow_cloud_llm = ?")
            params.append(int(allow_cloud_llm))
        if name is not None:
            sets.append("name = ?")
            params.append(name)
        if sets:
            self.db.execute(
                f"UPDATE repos SET {', '.join(sets)} WHERE repo_id = ?", (*params, repo_id)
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
        """Move everything of repo ``src`` into ``dst`` and drop ``src``.

        Returns the ids of the chunks that changed repo (their vector metadata must follow).
        """
        if src == dst:
            return []
        with self.db.tx():
            moved = [
                r[0] for r in self.db.query("SELECT chunk_id FROM chunks WHERE repo_id = ?", (src,))
            ]
            for table in ("repo_aliases", "sessions", "chunks", "decisions"):
                self.db.execute(f"UPDATE {table} SET repo_id = ? WHERE repo_id = ?", (dst, src))
            self.db.execute("DELETE FROM repos WHERE repo_id = ?", (src,))
        return moved

    # ------------------------------------------------------------------ ingest files
    def get_file(self, path: str) -> FileRow | None:
        r = self.db.query_one("SELECT * FROM ingest_files WHERE path = ?", (path,))
        if r is None:
            return None
        return FileRow(**{k: r[k] for k in FileRow.__dataclass_fields__})

    def upsert_file(
        self,
        *,
        path: str,
        agent: str,
        fmt: str,
        parser_version: str,
        size: int,
        mtime_ns: int,
        status: str = "partial",
    ) -> int:
        self.db.execute(
            """INSERT INTO ingest_files(agent, path, format, parser_version, size_bytes, mtime_ns,
                                        status, last_ingested_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET size_bytes = excluded.size_bytes,
                 mtime_ns = excluded.mtime_ns, parser_version = excluded.parser_version""",
            (agent, path, fmt, parser_version, size, mtime_ns, status, to_iso(utcnow())),
        )
        return int(self.db.scalar("SELECT file_id FROM ingest_files WHERE path = ?", (path,)))

    def commit_cursor(
        self,
        file_id: int,
        *,
        offset: int,
        lines: int,
        head: str | None,
        tail: str | None,
        content_sha: str | None,
        parser_version: str,
        size: int,
        mtime_ns: int,
        bad_lines: int,
        status: str = "ok",
    ) -> None:
        self.db.execute(
            """UPDATE ingest_files SET committed_offset = ?, committed_lines = ?, head_sha256 = ?,
                 tail_sha256 = ?, content_sha256 = ?, parser_version = ?, size_bytes = ?,
                 mtime_ns = ?, bad_lines = bad_lines + ?, status = ?, last_error_code = NULL,
                 last_ingested_at = ?
               WHERE file_id = ?""",
            (
                offset,
                lines,
                head,
                tail,
                content_sha,
                parser_version,
                size,
                mtime_ns,
                bad_lines,
                status,
                to_iso(utcnow()),
                file_id,
            ),
        )

    def reset_file(self, file_id: int) -> None:
        self.db.execute(
            "UPDATE ingest_files SET committed_offset = 0, committed_lines = 0, "
            "head_sha256 = NULL, "
            "tail_sha256 = NULL, content_sha256 = NULL, bad_lines = 0 WHERE file_id = ?",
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
        cols = (
            "session_id",
            "native_session_id",
            "agent",
            "title",
            "started_at",
            "ended_at",
            "cwd",
            "repo_id",
            "git_branch",
            "git_commit",
            "branch_source",
            "parent_session_id",
            "forked_from_session_id",
            "cli_version",
            "format_version",
            "status",
            "is_sidechain",
        )
        defaults = {"branch_source": "unknown", "status": "live", "is_sidechain": 0}
        vals = [s.get(c) if s.get(c) is not None else defaults.get(c) for c in cols]
        self.db.execute(
            f"""INSERT INTO sessions({", ".join(cols)}) VALUES ({", ".join("?" for _ in cols)})
                ON CONFLICT(session_id) DO UPDATE SET
                  title = COALESCE(excluded.title, sessions.title),
                  started_at = MIN(sessions.started_at, excluded.started_at),
                  ended_at = MAX(COALESCE(sessions.ended_at, ''), COALESCE(excluded.ended_at, '')),
                  cwd = COALESCE(sessions.cwd, excluded.cwd),
                  repo_id = COALESCE(excluded.repo_id, sessions.repo_id),
                  git_branch = COALESCE(excluded.git_branch, sessions.git_branch),
                  git_commit = COALESCE(excluded.git_commit, sessions.git_commit),
                  branch_source = CASE WHEN excluded.branch_source != 'unknown'
                                  THEN excluded.branch_source ELSE sessions.branch_source END,
                  parent_session_id = COALESCE(excluded.parent_session_id,
                                               sessions.parent_session_id),
                  forked_from_session_id = COALESCE(excluded.forked_from_session_id,
                                                    sessions.forked_from_session_id),
                  cli_version = COALESCE(excluded.cli_version, sessions.cli_version),
                  format_version = CASE WHEN sessions.format_version = 'placeholder'
                                   THEN excluded.format_version ELSE sessions.format_version END,
                  is_sidechain = excluded.is_sidechain""",
            vals,
        )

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
        self.db.execute(
            f"""UPDATE sessions SET
                  message_count = (SELECT COUNT(*) FROM messages m
                                   WHERE m.session_id = sessions.session_id
                                   AND m.raw_type NOT IN ({_q(STRUCTURAL_TYPES)})),
                  active_message_count = (SELECT COUNT(*) FROM messages m
                                   WHERE m.session_id = sessions.session_id
                                   AND m.is_active_branch = 1
                                   AND m.raw_type NOT IN ({_q(STRUCTURAL_TYPES)})),
                  discarded_message_count = (SELECT COUNT(*) FROM messages m
                                   WHERE m.session_id = sessions.session_id
                                   AND m.is_active_branch = 0
                                   AND m.raw_type NOT IN ({_q(STRUCTURAL_TYPES)}))
                WHERE session_id = ?""",
            (*STRUCTURAL_TYPES, *STRUCTURAL_TYPES, *STRUCTURAL_TYPES, session_id),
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
        sql = (
            f"INSERT INTO messages({', '.join(MESSAGE_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in MESSAGE_COLUMNS)}) "
            f"ON CONFLICT(message_id) DO UPDATE SET "
            + ", ".join(f"{c} = excluded.{c}" for c in _MESSAGE_UPDATE)
        )
        self.db.executemany(sql, [tuple(r.get(c) for c in MESSAGE_COLUMNS) for r in rows])

    def delete_messages_from_file(self, file_id: int) -> None:
        self.db.execute("DELETE FROM messages WHERE source_file_id = ?", (file_id,))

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
                      is_active_branch,
                      inherited, ts
               FROM messages WHERE session_id = ? AND source_file_id IS NOT NULL
               ORDER BY source_offset, source_line""",
            (session_id,),
        )

    def drop_vanished_messages(self, message_ids: Iterable[str]) -> set[str]:
        """Messages that disappeared from their rewritten source file. Deleted, except the ones
        cited as decision evidence: those are detached (``source_file_id = NULL``) and inactive,
        so they never take part in branch resolution again. Returns the affected session ids."""
        ids = sorted(set(message_ids))
        sessions: set[str] = set()
        for i in range(0, len(ids), 500):
            part = ids[i : i + 500]
            marks = ",".join("?" for _ in part)
            sessions.update(
                r[0]
                for r in self.db.query(
                    f"SELECT DISTINCT session_id FROM messages WHERE message_id IN ({marks})", part
                )
            )
            cited = {
                r[0]
                for r in self.db.query(
                    "SELECT DISTINCT message_id FROM decision_evidence "
                    f"WHERE message_id IN ({marks})",
                    part,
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
        sql = "SELECT * FROM messages WHERE session_id = ?"
        if active_only:
            sql += " AND is_active_branch = 1"
        sql += " ORDER BY ts, source_offset, source_line"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.db.query(sql, (session_id,))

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
            f"INSERT INTO chunks({', '.join(CHUNK_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in CHUNK_COLUMNS)})",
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


def _q(items: Sequence[str]) -> str:
    return ", ".join("?" for _ in items)


def _repo(r: sqlite3.Row) -> Repo:
    return Repo(
        repo_id=r["repo_id"],
        name=r["name"],
        root_path=r["root_path"],
        remote_url=r["remote_url"],
        is_confidential=bool(r["is_confidential"]),
        allow_cloud_llm=bool(r["allow_cloud_llm"]),
    )


# ---------------------------------------------------------------------------------- decisions
DECISION_COLUMNS = (
    "decision_id",
    "repo_id",
    "branch",
    "topic",
    "title",
    "statement",
    "rationale",
    "alternatives",
    "status",
    "superseded_by",
    "valid_from",
    "valid_to",
    "confidence",
    "created_by",
    "created_at",
)


class DecisionStore:
    """Decisions, evidence and links. Status transitions keep the schema CHECKs valid."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, decision_id: str) -> sqlite3.Row | None:
        return self.db.query_one("SELECT * FROM decisions WHERE decision_id = ?", (decision_id,))

    def insert(self, row: dict[str, Any], evidence: Sequence[tuple[str, str]]) -> None:
        """``evidence``: ``(message_id, quote)`` pairs (redacted)."""
        values = dict(row)
        values.setdefault("created_at", to_iso(utcnow()))
        if isinstance(values.get("alternatives"), list):
            values["alternatives"] = json.dumps(values["alternatives"], ensure_ascii=False)
        self.db.execute(
            f"INSERT INTO decisions({', '.join(DECISION_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in DECISION_COLUMNS)})",
            tuple(values.get(c) for c in DECISION_COLUMNS),
        )
        self.db.executemany(
            "INSERT OR IGNORE INTO decision_evidence(decision_id, message_id, quote) "
            "VALUES (?,?,?)",
            [(row["decision_id"], m, q) for m, q in evidence],
        )

    def supersede(
        self, old_id: str, new_id: str, at: str, created_by: str, confidence: float = 1.0
    ) -> None:
        self.db.execute(
            "UPDATE decisions SET status = 'superseded', superseded_by = ?, valid_to = ?, "
            "embedded_model = NULL WHERE decision_id = ?",
            (new_id, at, old_id),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO decision_links(src_decision_id, dst_decision_id, relation, "
            "confidence, created_by, created_at) VALUES (?,?, 'supersedes', ?,?,?)",
            (new_id, old_id, confidence, created_by, to_iso(utcnow())),
        )

    def list_for_repo(
        self,
        repo_id: str,
        *,
        statuses: Sequence[str] = ("active",),
        branch: str | None = None,
        topic: str | None = None,
        limit: int = 50,
    ) -> list[sqlite3.Row]:
        sql = f"SELECT * FROM decisions WHERE repo_id = ? AND status IN ({_q(statuses)})"
        params: list[Any] = [repo_id, *statuses]
        if branch is not None:
            sql += " AND (branch = ? OR branch IS NULL)"
            params.append(branch)
        if topic is not None:
            sql += " AND topic = ?"
            params.append(topic)
        sql += " ORDER BY valid_from DESC, decision_id LIMIT ?"
        params.append(limit)
        return self.db.query(sql, params)

    def evidence(self, decision_id: str) -> list[sqlite3.Row]:
        return self.db.query(
            """SELECT e.message_id, e.quote, m.session_id, m.agent, m.ts
               FROM decision_evidence e JOIN messages m ON m.message_id = e.message_id
               WHERE e.decision_id = ? ORDER BY m.ts""",
            (decision_id,),
        )

    def pending_embedding(self, limit: int) -> list[sqlite3.Row]:
        return self.db.query(
            "SELECT * FROM decisions WHERE embedded_model IS NULL ORDER BY decision_rowid LIMIT ?",
            (limit,),
        )
