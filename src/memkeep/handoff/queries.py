"""Database query helpers backing ``HandoffBuilder`` sections."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from memkeep.models.handoff import (
    ActiveDecisionItem,
    CommandItem,
    FileTouched,
    SupersededItem,
)
from memkeep.store.db import Database
from memkeep.store.repo import Store
from memkeep.timeutil import parse_ts, utcnow

MAX_ACTIVE_DECISIONS = 10
MAX_SUPERSEDED = 10
MAX_FILES = 20
MAX_COMMANDS = 10
_FILE_OPS = {"file_edit": "edit", "file_read": "read"}


def parse_dt(value: str | None) -> datetime:
    return parse_ts(value) or utcnow()


def parse_calls(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    data = json.loads(raw)
    return [c for c in data if isinstance(c, dict) and not c.get("echo")]


def norm_path(path: str) -> str:
    return path.replace("\\", "/").rstrip("/")


def relative_path(path: str, roots: Sequence[str]) -> str:
    p = norm_path(path)
    low = p.casefold()
    for root in roots:
        r = root.casefold()
        if low == r:
            return "."
        if low.startswith(r + "/"):
            return p[len(root) + 1 :]
    return p


@dataclass(frozen=True)
class LookbackQuery:
    """Scope parameters for selecting handoff lookback sessions."""

    repo_id: str
    branch: str | None
    agents: Sequence[str]
    base_row: Any
    lookback_sessions: int


def query_lookback_sessions(db: Database, spec: LookbackQuery) -> list[Any]:
    base_row = spec.base_row
    limit = spec.lookback_sessions - (1 if base_row is not None else 0)
    if limit <= 0:
        return [base_row] if base_row is not None else []
    agents_json = json.dumps(list(spec.agents)) if spec.agents else ""
    base_ts = base_row["ended_at"] or base_row["started_at"] if base_row is not None else None
    base_id = base_row["session_id"] if base_row is not None else None
    rows = db.query(
        """SELECT s.* FROM sessions s
           WHERE s.repo_id = ?
             AND s.tombstoned = 0
             AND s.parent_session_id IS NULL
             AND s.is_sidechain = 0
             AND s.agent != 'manual'
             AND s.format_version NOT IN ('placeholder', 'manual')
             AND s.active_message_count > 0
             AND (? IS NULL OR s.git_branch = ?)
             AND (? = '' OR s.agent IN (SELECT value FROM json_each(?)))
             AND (? IS NULL OR (COALESCE(s.ended_at, s.started_at) <= ? AND s.session_id != ?))
           ORDER BY COALESCE(s.ended_at, s.started_at) DESC, s.session_id DESC
           LIMIT ?""",
        (
            spec.repo_id,
            spec.branch,
            spec.branch,
            agents_json,
            agents_json,
            base_id,
            base_ts,
            base_id,
            limit,
        ),
    )
    return ([base_row] if base_row is not None else []) + list(rows)


def _evidence_ref(db: Database, decision_id: str) -> str:
    row = db.query_one(
        """SELECT m.agent, m.session_id, m.native_id FROM decision_evidence e
           JOIN messages m ON m.message_id = e.message_id WHERE e.decision_id = ?
           ORDER BY m.ts LIMIT 1""",
        (decision_id,),
    )
    if row is None:
        return "—"
    session = row["session_id"].split(":", 1)[-1]
    return f"{row['agent']}/{session}#{row['native_id']}"


def query_decisions(
    db: Database, repo_id: str, branch: str | None
) -> tuple[list[ActiveDecisionItem], list[SupersededItem]]:
    active = [
        ActiveDecisionItem(
            decision_id=d["decision_id"],
            title=d["title"],
            statement=d["statement"],
            since=parse_dt(d["valid_from"]),
            evidence=_evidence_ref(db, d["decision_id"]),
        )
        for d in db.query(
            """SELECT * FROM decisions d
               WHERE d.repo_id = ?
                 AND (? IS NULL OR d.branch IS NULL OR d.branch = ?)
                 AND d.status = 'active'
               ORDER BY valid_from DESC, decision_id DESC LIMIT ?""",
            (repo_id, branch, branch, MAX_ACTIVE_DECISIONS),
        )
    ]
    superseded = [
        SupersededItem(
            decision_id=d["decision_id"],
            title=d["title"],
            superseded_by=d["superseded_by"],
            superseded_by_title=d["new_title"] or "",
            at=parse_dt(d["valid_to"]),
        )
        for d in db.query(
            """SELECT d.*, n.title AS new_title FROM decisions d
               LEFT JOIN decisions n ON n.decision_id = d.superseded_by
               WHERE d.repo_id = ?
                 AND (? IS NULL OR d.branch IS NULL OR d.branch = ?)
                 AND d.status = 'superseded'
               ORDER BY d.valid_to DESC, d.decision_id DESC LIMIT ?""",
            (repo_id, branch, branch, MAX_SUPERSEDED),
        )
    ]
    return active, superseded


def _collect_exit_codes(rows: Sequence[Any]) -> dict[tuple[str, str], int | None]:
    exit_codes: dict[tuple[str, str], int | None] = {}
    for r in rows:
        if r["kind"] != "tool_result":
            continue
        for c in parse_calls(r["tool_calls_json"]):
            key = c.get("call_id") or r["tool_result_for"]
            if key and c.get("exit_code") is not None:
                exit_codes[(r["session_id"], key)] = c["exit_code"]
    return exit_codes


def _record_call_activity(
    call: dict[str, Any],
    context: tuple[Any, int, list[str]],
    exit_codes: dict[tuple[str, str], int | None],
    buckets: tuple[dict[str, dict[str, Any]], list[tuple[str, int | None, str, int]]],
) -> None:
    row, idx, roots = context
    files, commands = buckets
    kind = call.get("canonical_kind")
    if kind in _FILE_OPS:
        op = (
            "write"
            if call.get("name") in ("Write", "write_file", "write_to_file")
            else _FILE_OPS[kind]
        )
        for p in call.get("paths") or []:
            rel = relative_path(p, roots)
            entry = files.setdefault(rel, {"ops": [], "count": 0, "last": row["ts"]})
            if op not in entry["ops"]:
                entry["ops"].append(op)
            entry["count"] += 1
            entry["last"] = max(entry["last"], row["ts"])
    elif kind == "shell" and call.get("command"):
        code = exit_codes.get((row["session_id"], call.get("call_id") or ""))
        if code is None:
            code = call.get("exit_code")
        commands.append((str(call["command"]), code, row["ts"], idx))


def _query_roots(store: Store, repo: Any, session_ids: Sequence[str]) -> list[str]:
    roots = {norm_path(repo.root_path)} if repo.root_path else set()
    roots |= {norm_path(a) for a, _ in store.aliases(repo.repo_id)}
    for (cwd,) in store.db.query(
        "SELECT cwd FROM sessions WHERE session_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(session_ids)),),
    ):
        if cwd:
            roots.add(norm_path(cwd))
    return sorted((r for r in roots if r), key=len, reverse=True)


def query_activity(
    store: Store, repo: Any, session_ids: Sequence[str]
) -> tuple[list[FileTouched], list[CommandItem]]:
    if not session_ids:
        return [], []
    rows = store.db.query(
        """SELECT message_id, session_id, ts, tool_calls_json, tool_result_for, kind
           FROM messages
           WHERE session_id IN (SELECT value FROM json_each(?))
             AND is_active_branch = 1 AND is_sidechain = 0 AND tool_calls_json IS NOT NULL
           ORDER BY ts, message_id""",
        (json.dumps(list(session_ids)),),
    )
    exit_codes = _collect_exit_codes(rows)
    roots = _query_roots(store, repo, session_ids)
    files: dict[str, dict[str, Any]] = {}
    commands: list[tuple[str, int | None, str, int]] = []
    for i, r in enumerate(rows):
        if r["kind"] == "tool_result":
            continue
        for c in parse_calls(r["tool_calls_json"]):
            _record_call_activity(c, (r, i, roots), exit_codes, (files, commands))
    files_out = [
        FileTouched(path=path, ops=sorted(f["ops"]), last_ts=parse_dt(f["last"]), count=f["count"])
        for path, f in sorted(
            files.items(), key=lambda kv: (kv[1]["last"], kv[1]["count"], kv[0]), reverse=True
        )
    ][:MAX_FILES]
    latest = {cmd[0]: cmd for cmd in commands}
    ordered = sorted(latest.values(), key=lambda c: (c[2], c[3]), reverse=True)
    failed = [c for c in ordered if c[1] not in (None, 0)]
    rest = [c for c in ordered if c[1] in (None, 0)]
    cmds_out = [
        CommandItem(command=cmd, exit_code=code, ts=parse_dt(ts))
        for cmd, code, ts, _ in (failed + rest)[:MAX_COMMANDS]
    ]
    return files_out, cmds_out


def query_redactions(db: Database, session_ids: Sequence[str]) -> int:
    if not session_ids:
        return 0
    return int(
        db.scalar(
            "SELECT COALESCE(SUM(redaction_count), 0) FROM messages "
            "WHERE session_id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(session_ids)),),
        )
    )
