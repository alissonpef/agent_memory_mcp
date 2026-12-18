"""SQL templates, column lists, and value objects for ``memkeep.store.repo``."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from memkeep.models.canonical import Repo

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
SESSION_COLUMNS = (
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
BATCH_SIZE = 500

UPSERT_SESSION_SQL = """INSERT INTO sessions(
    session_id, native_session_id, agent, title, started_at, ended_at, cwd, repo_id,
    git_branch, git_commit, branch_source, parent_session_id, forked_from_session_id,
    cli_version, format_version, status, is_sidechain
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
    parent_session_id = COALESCE(excluded.parent_session_id, sessions.parent_session_id),
    forked_from_session_id = COALESCE(
        excluded.forked_from_session_id, sessions.forked_from_session_id
    ),
    cli_version = COALESCE(excluded.cli_version, sessions.cli_version),
    format_version = CASE WHEN sessions.format_version = 'placeholder'
                     THEN excluded.format_version ELSE sessions.format_version END,
    is_sidechain = excluded.is_sidechain"""

UPSERT_MESSAGES_SQL = """INSERT INTO messages(
    message_id, native_id, session_id, parent_id, agent, role, kind, ts, text,
    tool_calls_json, tool_result_for, api_message_id, is_active_branch, is_sidechain,
    inherited, model, cwd, git_branch, raw_type, source_file_id, source_line,
    source_offset, redaction_count
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(message_id) DO UPDATE SET
    native_id = excluded.native_id, parent_id = excluded.parent_id,
    role = excluded.role, kind = excluded.kind, ts = excluded.ts, text = excluded.text,
    tool_calls_json = excluded.tool_calls_json, tool_result_for = excluded.tool_result_for,
    api_message_id = excluded.api_message_id, is_active_branch = excluded.is_active_branch,
    is_sidechain = excluded.is_sidechain, inherited = excluded.inherited,
    model = excluded.model, cwd = excluded.cwd, git_branch = excluded.git_branch,
    raw_type = excluded.raw_type, source_file_id = excluded.source_file_id,
    source_line = excluded.source_line, source_offset = excluded.source_offset,
    redaction_count = excluded.redaction_count"""

INSERT_CHUNKS_SQL = """INSERT INTO chunks(
    chunk_id, session_id, repo_id, branch, agent, ts_start, ts_end, message_ids,
    title, text, ident, is_active, is_sidechain, token_estimate, content_sha256,
    embedded_model
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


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


@dataclass(frozen=True)
class FileMeta:
    """Source file metadata recorded on discovery before streaming ingestion."""

    path: str
    agent: str
    fmt: str
    parser_version: str
    size: int
    mtime_ns: int
    status: str = "partial"


@dataclass(frozen=True)
class CursorCommit:
    """Final cursor checkpoint written after the last parsed batch succeeds."""

    offset: int
    lines: int
    head: str | None
    tail: str | None
    content_sha: str | None
    parser_version: str
    size: int
    mtime_ns: int
    bad_lines: int
    status: str = "ok"


def row_to_repo(r: sqlite3.Row) -> Repo:
    return Repo(
        repo_id=r["repo_id"],
        name=r["name"],
        root_path=r["root_path"],
        remote_url=r["remote_url"],
        is_confidential=bool(r["is_confidential"]),
        allow_cloud_llm=bool(r["allow_cloud_llm"]),
    )
