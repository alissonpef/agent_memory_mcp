"""Export and backup of the SQLite store (derived indexes are rebuilt, never copied)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from memkeep.store.db import latest_schema_version

EXPORT_FORMAT = "memkeep-export/1"


class ExportError(RuntimeError):
    """Raised for an unknown repository or an unusable destination."""


def _open_ro(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise ExportError(f"no database at {db_path}")
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...]) -> Iterator[dict[str, Any]]:
    for row in conn.execute(sql, params):
        yield dict(row)


def export_repo(db_path: Path, repo: str, out: Path) -> dict[str, int]:
    """Write one repository as JSON Lines (header, sessions, messages, decisions, links).

    Message text is the already-redacted text stored in the index; nothing is re-read from the
    agents' own history files.
    """
    conn = _open_ro(db_path)
    try:
        repo_row = conn.execute(
            "SELECT * FROM repos WHERE repo_id = ? OR name = ?", (repo, repo)
        ).fetchone()
        if repo_row is None:
            raise ExportError(f"unknown repository: {repo}")
        repo_id = repo_row["repo_id"]
        if out.exists():
            raise ExportError(f"destination already exists: {out}")
        counts = {"sessions": 0, "messages": 0, "decisions": 0, "decision_links": 0}
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(out.suffix + ".part")
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:

            def emit(kind: str, payload: dict[str, Any]) -> None:
                fh.write(json.dumps({"type": kind, **payload}, ensure_ascii=False, default=str))
                fh.write("\n")

            header = {
                "format": EXPORT_FORMAT,
                "schema_version": latest_schema_version(),
                "repo": dict(repo_row),
            }
            emit("header", header)
            sessions = list(
                _rows(
                    conn,
                    "SELECT * FROM sessions WHERE repo_id = ? AND tombstoned = 0 "
                    "ORDER BY started_at",
                    (repo_id,),
                )
            )
            for s in sessions:
                emit("session", s)
                counts["sessions"] += 1
                for m in _rows(
                    conn,
                    "SELECT * FROM messages WHERE session_id = ? ORDER BY ts, source_line",
                    (s["session_id"],),
                ):
                    emit("message", m)
                    counts["messages"] += 1
            for d in _rows(
                conn, "SELECT * FROM decisions WHERE repo_id = ? ORDER BY valid_from", (repo_id,)
            ):
                emit("decision", d)
                counts["decisions"] += 1
            for link in _rows(
                conn,
                "SELECT l.* FROM decision_links l JOIN decisions d "
                "ON d.decision_id = l.src_decision_id WHERE d.repo_id = ?",
                (repo_id,),
            ):
                emit("decision_link", link)
                counts["decision_links"] += 1
        tmp.replace(out)
        return counts
    finally:
        conn.close()


def backup_database(db_path: Path, dest: Path) -> Path:
    """Consistent single-file snapshot with `VACUUM INTO` (safe while the daemon is running)."""
    if not db_path.exists():
        raise ExportError(f"no database at {db_path}")
    if dest.exists():
        raise ExportError(f"destination already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        conn.execute("VACUUM INTO ?", (str(dest),))
    finally:
        conn.close()
    return dest
