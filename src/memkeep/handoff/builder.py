"""``HandoffBuilder.build(HandoffInput) -> Handoff``: extractive and deterministic (PRD 5.7.2).

Everything comes from the index, never from an LLM: the base session is the most recent main
session of the repo/branch (no subagents, no manual notes), and only messages on its active
branch are read. Sections 5 and 6 look at the last ``lookback_sessions`` sessions. When the
Markdown exceeds ``max_tokens`` the builder drops items from section 8, then 7, 6 and 5;
sections 1 to 4 are never cut (PRD 5.13).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from memkeep import __version__
from memkeep.config import Settings
from memkeep.handoff.llm_summary import rewrite_sections
from memkeep.handoff.render import estimate_tokens, render_markdown
from memkeep.llm.gateway import LlmGateway
from memkeep.models.canonical import Repo
from memkeep.models.handoff import (
    ActiveDecisionItem,
    BaseSession,
    CommandItem,
    CurrentState,
    FileTouched,
    Handoff,
    HandoffInput,
    HandoffRepo,
    NextStep,
    OpenItem,
    SourcedText,
    SupersededItem,
)
from memkeep.models.tools import MemkeepToolError
from memkeep.search.service import resolve_branch, resolve_repo
from memkeep.store.repo import Store
from memkeep.timeutil import parse_ts, utcnow

OBJECTIVE_MAX = 600
STATE_MAX = 1200
MAX_ACTIVE_DECISIONS = 10
MAX_SUPERSEDED = 10
MAX_FILES = 20
MAX_COMMANDS = 10
MAX_OPEN_ITEMS = 10
MAX_NEXT_STEPS = 6
LIVE_IDLE_SECONDS = 1800

_FILE_OPS = {"file_edit": "edit", "file_read": "read"}
_DONE = {"completed", "complete", "done", "cancelled", "canceled", "success"}
_NEXT_MARKERS = re.compile(
    r"(pr[oó]xim[oa]s?\s+passos?|next\s+steps?|\btodo\b|\bfalta(?:m)?\b|\bpendente|\bpending\b|\bremaining\b)",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")

# A session that can serve as the base: main thread of a real agent with some active content.
_MAIN_SESSION = (
    "s.repo_id = ? AND s.tombstoned = 0 AND s.parent_session_id IS NULL AND s.is_sidechain = 0 "
    "AND s.agent != 'manual' AND s.format_version NOT IN ('placeholder', 'manual') "
    "AND s.active_message_count > 0"
)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _calls(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    data = json.loads(raw)
    return [c for c in data if isinstance(c, dict) and not c.get("echo")]


def _dt(value: str | None) -> datetime:
    return parse_ts(value) or utcnow()


@dataclass
class _Ctx:
    repo: Repo
    branch: str | None
    warnings: list[str] = field(default_factory=list)


class HandoffBuilder:
    def __init__(self, store: Store, settings: Settings, gateway: LlmGateway | None = None) -> None:
        self.store = store
        self.settings = settings
        self.gateway = gateway
        self.db = store.db

    # ------------------------------------------------------------------ public
    def build(self, req: HandoffInput, *, fallback_cwd: str | None = None) -> Handoff:
        base_row = None
        if req.session_id:
            base_row = self.store.get_session(req.session_id)
            if base_row is None or base_row["tombstoned"] or base_row["repo_id"] is None:
                raise MemkeepToolError("SESSION_NOT_FOUND", f"session not found: {req.session_id}")
            repo = self.store.get_repo(base_row["repo_id"])
            if repo is None:
                raise MemkeepToolError(
                    "SESSION_NOT_FOUND", f"session has no repository: {req.session_id}"
                )
            if req.repo or req.cwd:
                asked = resolve_repo(self.store, req.repo, req.cwd, fallback_cwd)
                if asked.repo_id != repo.repo_id:
                    raise MemkeepToolError(
                        "INVALID_ARGUMENT", "session_id belongs to another repository"
                    )
            branch: str | None = base_row["git_branch"]
            warnings: list[str] = []
        else:
            repo = resolve_repo(self.store, req.repo, req.cwd, fallback_cwd)
            branch, warnings = resolve_branch(req.branch, req.cwd or fallback_cwd)
        ctx = _Ctx(repo=repo, branch=branch, warnings=list(warnings))

        sessions = self._sessions(ctx, req, base_row)
        if base_row is None and sessions:
            base_row = sessions[0]
        if ctx.branch is None and base_row is not None:
            ctx.branch = base_row["git_branch"]
        lookback_ids = [s["session_id"] for s in sessions]

        h = Handoff(
            handoff_id=_new_handoff_id(),
            generated_at=utcnow(),
            repo=HandoffRepo(repo_id=repo.repo_id, name=repo.name),
            branch=ctx.branch,
            branch_source=base_row["branch_source"] if base_row is not None else "unknown",
            sessions_considered=lookback_ids,
        )
        if base_row is None:
            ctx.warnings.append("no_sessions: nenhuma sessão indexada para este repositório/branch")
        else:
            base_id = base_row["session_id"]
            msgs = self._active_messages(base_id)
            h.base_session = self._base_session(base_row)
            h.objective = self._objective(base_row, msgs)
            h.current_state = self._current_state(msgs)
            h.open_items = self._open_items(msgs)
            h.next_steps = self._next_steps(msgs)
            if req.summary_mode == "llm":
                ctx.warnings.append(self._llm_summary(h, msgs))
            redacted_base = sum(int(m["redaction_count"]) for m in msgs)
            if redacted_base:
                ctx.warnings.append(f"{redacted_base} segredos redigidos nesta sessão")
            if base_row["branch_source"] != "native":
                ctx.warnings.append(f"branch inferido ({base_row['branch_source']})")
            if h.base_session.status == "live":
                ctx.warnings.append("sessão base em andamento (live)")
        h.active_decisions, h.recently_superseded = self._decisions(ctx)
        h.files_touched, h.recent_commands = self._activity(ctx, lookback_ids)
        h.redacted_secrets = self._redactions(lookback_ids)
        h.warnings = ctx.warnings
        return self._finish(h, req)

    def _llm_summary(self, h: Handoff, msgs: Sequence[Any]) -> str:
        """Sections 1, 2 and 8 through the local model; the extractive text on any failure."""
        if self.gateway is None:
            return "llm_summary_unavailable: no LLM gateway; extractive sections kept"
        return rewrite_sections(h, msgs, self.gateway) or (
            "summary_mode=llm: seções 1, 2 e 8 reescritas pelo modelo local (citações validadas)"
        )

    # ------------------------------------------------------------------ sessions
    def _sessions(self, ctx: _Ctx, req: HandoffInput, base_row: Any) -> list[Any]:
        sql = f"SELECT s.* FROM sessions s WHERE {_MAIN_SESSION}"
        params: list[Any] = [ctx.repo.repo_id]
        if ctx.branch:
            sql += " AND s.git_branch = ?"
            params.append(ctx.branch)
        if req.from_agents:
            sql += f" AND s.agent IN ({', '.join('?' for _ in req.from_agents)})"
            params.extend(req.from_agents)
        if base_row is not None:
            sql += " AND COALESCE(s.ended_at, s.started_at) <= ? AND s.session_id != ?"
            params += [base_row["ended_at"] or base_row["started_at"], base_row["session_id"]]
        sql += " ORDER BY COALESCE(s.ended_at, s.started_at) DESC, s.session_id DESC LIMIT ?"
        limit = req.lookback_sessions - (1 if base_row is not None else 0)
        params.append(limit)
        rows = self.db.query(sql, params) if limit > 0 else []
        return ([base_row] if base_row is not None else []) + list(rows)

    def _active_messages(self, session_id: str) -> list[Any]:
        return self.db.query(
            """SELECT * FROM messages
               WHERE session_id = ? AND is_active_branch = 1 AND is_sidechain = 0
               AND kind != 'meta' ORDER BY source_offset, source_line, message_id""",
            (session_id,),
        )

    def _base_session(self, row: Any) -> BaseSession:
        idle = parse_ts(row["ended_at"]) or parse_ts(row["started_at"])
        live = (
            row["status"] == "live"
            and idle is not None
            and (utcnow() - idle).total_seconds() < LIVE_IDLE_SECONDS
        )
        return BaseSession(
            session_id=row["session_id"],
            agent=row["agent"],
            started_at=_dt(row["started_at"]),
            ended_at=parse_ts(row["ended_at"]),
            status="live" if live else "closed",
            active_messages=row["active_message_count"],
            discarded_messages=row["discarded_message_count"],
        )

    # ------------------------------------------------------------------ sections 1, 2
    @staticmethod
    def _objective(base: Any, msgs: Sequence[Any]) -> SourcedText | None:
        prompts = [
            m
            for m in msgs
            if m["role"] == "user" and m["kind"] == "text" and (m["text"] or "").strip()
        ]
        own = [m for m in prompts if not m["inherited"]]
        first = (own or prompts or [None])[0]
        title = (base["title"] or "").strip()
        if first is None:
            return (
                SourcedText(text=_clip(title, OBJECTIVE_MAX), source_message_id=None)
                if title
                else None
            )
        body = first["text"].strip()
        text = f"{title}\n{body}" if title and not body.startswith(title) else body
        return SourcedText(text=_clip(text, OBJECTIVE_MAX), source_message_id=first["message_id"])

    @staticmethod
    def _last_assistant(msgs: Sequence[Any]) -> Any:
        for m in reversed(msgs):
            if m["role"] == "assistant" and m["kind"] == "text" and (m["text"] or "").strip():
                return m
        return None

    def _current_state(self, msgs: Sequence[Any]) -> CurrentState | None:
        last = self._last_assistant(msgs)
        if last is None:
            return None
        return CurrentState(
            text=_clip(last["text"], STATE_MAX), source_message_ids=[last["message_id"]]
        )

    # ------------------------------------------------------------------ sections 7, 8
    def _open_items(self, msgs: Sequence[Any]) -> list[OpenItem]:
        items: list[OpenItem] = []
        plan = None
        for m in reversed(msgs):
            calls = [c for c in _calls(m["tool_calls_json"]) if c.get("canonical_kind") == "plan"]
            if any(_plan_entries(c.get("args_redacted") or {}) for c in calls):
                plan = (m, calls)
                break
        if plan is not None:
            m, calls = plan
            for c in calls:
                for text, status in _plan_entries(c.get("args_redacted") or {}):
                    if status is None or status.lower() not in _DONE:
                        items.append(
                            OpenItem(
                                text=text, source="todo_tool", source_message_id=m["message_id"]
                            )
                        )
        last_user = None
        for m in reversed(msgs):
            if m["role"] == "assistant" and m["kind"] == "text" and (m["text"] or "").strip():
                break
            if m["role"] == "user" and m["kind"] == "text" and (m["text"] or "").strip():
                last_user = m
                break
        if last_user is not None:
            items.append(
                OpenItem(
                    text=_clip(" ".join(last_user["text"].split()), 300),
                    source="user_request",
                    source_message_id=last_user["message_id"],
                )
            )
        return items[:MAX_OPEN_ITEMS]

    def _next_steps(self, msgs: Sequence[Any]) -> list[NextStep]:
        last = self._last_assistant(msgs)
        if last is None:
            return []
        out: list[NextStep] = []
        seen: set[str] = set()
        in_list = False
        for line in last["text"].splitlines():
            raw = line.strip()
            if not raw:
                in_list = False
                continue
            bullet = bool(_BULLET.match(raw))
            text = _BULLET.sub("", raw).strip()
            if _NEXT_MARKERS.search(text):
                in_list = text.endswith(":")
                for sentence in _SENTENCE.split(text):
                    if _NEXT_MARKERS.search(sentence) and not sentence.endswith(":"):
                        _add_step(out, seen, sentence, last["message_id"])
            elif in_list and bullet:
                _add_step(out, seen, text, last["message_id"])
            else:
                in_list = in_list and bullet
        return out[:MAX_NEXT_STEPS]

    # ------------------------------------------------------------------ sections 3, 4
    def _decisions(self, ctx: _Ctx) -> tuple[list[ActiveDecisionItem], list[SupersededItem]]:
        def scope(a: str) -> str:
            sql = f"{a}.repo_id = ?"
            return sql + (f" AND ({a}.branch IS NULL OR {a}.branch = ?)" if ctx.branch else "")

        params: list[Any] = [ctx.repo.repo_id] + ([ctx.branch] if ctx.branch else [])
        active = []
        for d in self.db.query(
            f"SELECT * FROM decisions d WHERE {scope('d')} AND d.status = 'active' "
            "ORDER BY valid_from DESC, decision_id DESC LIMIT ?",
            [*params, MAX_ACTIVE_DECISIONS],
        ):
            active.append(
                ActiveDecisionItem(
                    decision_id=d["decision_id"],
                    title=d["title"],
                    statement=d["statement"],
                    since=_dt(d["valid_from"]),
                    evidence=self._evidence(d["decision_id"]),
                )
            )
        superseded = []
        for d in self.db.query(
            f"""SELECT d.*, n.title AS new_title FROM decisions d
                LEFT JOIN decisions n ON n.decision_id = d.superseded_by
                WHERE {scope("d")}
                AND d.status = 'superseded' ORDER BY d.valid_to DESC, d.decision_id DESC LIMIT ?""",
            [*params, MAX_SUPERSEDED],
        ):
            superseded.append(
                SupersededItem(
                    decision_id=d["decision_id"],
                    title=d["title"],
                    superseded_by=d["superseded_by"],
                    superseded_by_title=d["new_title"] or "",
                    at=_dt(d["valid_to"]),
                )
            )
        return active, superseded

    def _evidence(self, decision_id: str) -> str:
        row = self.db.query_one(
            """SELECT m.agent, m.session_id, m.native_id FROM decision_evidence e
               JOIN messages m ON m.message_id = e.message_id WHERE e.decision_id = ?
               ORDER BY m.ts LIMIT 1""",
            (decision_id,),
        )
        if row is None:
            return "—"
        session = row["session_id"].split(":", 1)[-1]
        return f"{row['agent']}/{session}#{row['native_id']}"

    # ------------------------------------------------------------------ sections 5, 6
    def _activity(
        self, ctx: _Ctx, session_ids: Sequence[str]
    ) -> tuple[list[FileTouched], list[CommandItem]]:
        if not session_ids:
            return [], []
        marks = ", ".join("?" for _ in session_ids)
        rows = self.db.query(
            f"""SELECT message_id, session_id, ts, tool_calls_json, tool_result_for, kind
                FROM messages
                WHERE session_id IN ({marks}) AND is_active_branch = 1 AND is_sidechain = 0
                AND tool_calls_json IS NOT NULL ORDER BY ts, message_id""",
            list(session_ids),
        )
        exit_codes: dict[tuple[str, str], int | None] = {}
        for r in rows:
            if r["kind"] != "tool_result":
                continue
            for c in _calls(r["tool_calls_json"]):
                key = c.get("call_id") or r["tool_result_for"]
                if key and c.get("exit_code") is not None:
                    exit_codes[(r["session_id"], key)] = c["exit_code"]
        roots = self._roots(ctx, session_ids)
        files: dict[str, dict[str, Any]] = {}
        commands: list[tuple[str, int | None, str, int]] = []
        for i, r in enumerate(rows):
            if r["kind"] == "tool_result":
                continue
            for c in _calls(r["tool_calls_json"]):
                kind = c.get("canonical_kind")
                if kind in _FILE_OPS:
                    for p in c.get("paths") or []:
                        rel = _relative(p, roots)
                        f = files.setdefault(rel, {"ops": [], "count": 0, "last": r["ts"]})
                        op = _FILE_OPS[kind]
                        if c.get("name") in ("Write", "write_file", "write_to_file"):
                            op = "write"
                        if op not in f["ops"]:
                            f["ops"].append(op)
                        f["count"] += 1
                        f["last"] = max(f["last"], r["ts"])
                elif kind == "shell" and c.get("command"):
                    code = exit_codes.get((r["session_id"], c.get("call_id") or ""))
                    if code is None:
                        code = c.get("exit_code")
                    commands.append((str(c["command"]), code, r["ts"], i))
        files_out = [
            FileTouched(path=path, ops=sorted(f["ops"]), last_ts=_dt(f["last"]), count=f["count"])
            for path, f in sorted(
                files.items(), key=lambda kv: (kv[1]["last"], kv[1]["count"], kv[0]), reverse=True
            )
        ][:MAX_FILES]
        latest: dict[str, tuple[str, int | None, str, int]] = {}
        for cmd in commands:
            latest[cmd[0]] = cmd  # keep the most recent run of each command
        ordered = sorted(latest.values(), key=lambda c: (c[2], c[3]), reverse=True)
        failed = [c for c in ordered if c[1] not in (None, 0)]
        rest = [c for c in ordered if c[1] in (None, 0)]
        cmds_out = [
            CommandItem(command=cmd, exit_code=code, ts=_dt(ts))
            for cmd, code, ts, _ in (failed + rest)[:MAX_COMMANDS]
        ]
        return files_out, cmds_out

    def _roots(self, ctx: _Ctx, session_ids: Sequence[str]) -> list[str]:
        roots = {_norm(ctx.repo.root_path)} if ctx.repo.root_path else set()
        roots |= {_norm(a) for a, _ in self.store.aliases(ctx.repo.repo_id)}
        marks = ", ".join("?" for _ in session_ids)
        for (cwd,) in self.db.query(
            f"SELECT cwd FROM sessions WHERE session_id IN ({marks})", list(session_ids)
        ):
            if cwd:
                roots.add(_norm(cwd))
        return sorted((r for r in roots if r), key=len, reverse=True)

    def _redactions(self, session_ids: Sequence[str]) -> int:
        if not session_ids:
            return 0
        marks = ", ".join("?" for _ in session_ids)
        return int(
            self.db.scalar(
                "SELECT COALESCE(SUM(redaction_count), 0) FROM messages "
                f"WHERE session_id IN ({marks})",
                list(session_ids),
            )
        )

    # ------------------------------------------------------------------ budget
    def _finish(self, h: Handoff, req: HandoffInput) -> Handoff:
        lag = self._lag()

        def render() -> str:
            return render_markdown(
                h,
                version=__version__,
                lookback_sessions=req.lookback_sessions,
                index_lag_seconds=lag,
            )

        md = render()
        for section in ("next_steps", "open_items", "recent_commands", "files_touched"):
            items: list[Any] = getattr(h, section)
            while items and estimate_tokens(md) > req.max_tokens:
                items.pop()
                h.truncated = True
                md = render()
        if h.truncated:
            md = render()  # adds the truncation note
        h.token_estimate = estimate_tokens(md)
        if req.format != "json":
            h.markdown = md
        if req.format == "markdown":
            h.active_decisions, h.recently_superseded = [], []
            h.files_touched, h.recent_commands, h.open_items, h.next_steps = [], [], [], []
        return h

    def _lag(self) -> float | None:
        last = parse_ts(self.db.scalar("SELECT MAX(last_ingested_at) FROM ingest_files"))
        return round((utcnow() - last).total_seconds(), 1) if last else None


# ---------------------------------------------------------------------------------- helpers
def _new_handoff_id() -> str:
    from memkeep.backend import new_id

    return new_id("H")


def _plan_entries(args: dict[str, Any]) -> list[tuple[str, str | None]]:
    """TodoWrite ``todos[{content,status}]``, Gemini ``todos[{description,status}]``, Codex
    ``plan[{step,status}]``, Antigravity ``steps[str]``."""
    out: list[tuple[str, str | None]] = []
    for key in ("todos", "plan", "steps"):
        value = args.get(key)
        if not isinstance(value, list):
            continue
        for item in value:
            if isinstance(item, str) and item.strip():
                out.append((item.strip(), None))
            elif isinstance(item, dict):
                text = (
                    item.get("content")
                    or item.get("description")
                    or item.get("step")
                    or item.get("title")
                )
                status = item.get("status")
                if isinstance(text, str) and text.strip():
                    out.append((text.strip(), status if isinstance(status, str) else None))
    return out


def _add_step(out: list[NextStep], seen: set[str], text: str, message_id: str) -> None:
    text = text.strip().rstrip(":").strip()
    key = text.casefold()
    if len(text) < 4 or key in seen:
        return
    seen.add(key)
    out.append(NextStep(text=_clip(text, 300), source_message_id=message_id))


def _norm(path: str) -> str:
    return path.replace("\\", "/").rstrip("/")


def _relative(path: str, roots: Sequence[str]) -> str:
    p = _norm(path)
    low = p.casefold()
    for root in roots:
        r = root.casefold()
        if low == r:
            return "."
        if low.startswith(r + "/"):
            return p[len(root) + 1 :]
    return p
