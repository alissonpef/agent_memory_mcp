"""``HandoffBuilder.build(HandoffInput) -> Handoff``: extractive and deterministic (PRD 5.7.2)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from memkeep import __version__
from memkeep.backend_ops import new_id
from memkeep.config import Settings
from memkeep.handoff.llm_summary import rewrite_sections
from memkeep.handoff.queries import (
    LookbackQuery,
    parse_calls,
    parse_dt,
    query_activity,
    query_decisions,
    query_lookback_sessions,
    query_redactions,
)
from memkeep.handoff.render import estimate_tokens, render_markdown
from memkeep.llm.gateway import LlmGateway
from memkeep.models.canonical import Repo
from memkeep.models.handoff import (
    BaseSession,
    CurrentState,
    Handoff,
    HandoffInput,
    HandoffRepo,
    NextStep,
    OpenItem,
    SourcedText,
)
from memkeep.models.tools import MemkeepToolError
from memkeep.search.service import resolve_branch, resolve_repo
from memkeep.store.repo import Store
from memkeep.timeutil import parse_ts, utcnow

OBJECTIVE_MAX = 600
STATE_MAX = 1200
MAX_OPEN_ITEMS = 10
MAX_NEXT_STEPS = 6
MAX_STEP_CHARS = 300
MIN_STEP_LEN = 4
LIVE_IDLE_SECONDS = 1800

_DONE = {"completed", "complete", "done", "cancelled", "canceled", "success"}
_NEXT_MARKERS = re.compile(
    r"(pr[oó]xim[oa]s?\s+passos?|next\s+steps?|\btodo\b|\bfalta(?:m)?\b|\bpendente|\bpending\b|\bremaining\b)",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@dataclass
class _Ctx:
    repo: Repo
    branch: str | None
    warnings: list[str] = field(default_factory=list)


def _plan_entries(args: dict[str, Any]) -> list[tuple[str, str | None]]:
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
    if len(text) < MIN_STEP_LEN or key in seen:
        return
    seen.add(key)
    out.append(NextStep(text=_clip(text, MAX_STEP_CHARS), source_message_id=message_id))


class HandoffBuilder:
    def __init__(self, store: Store, settings: Settings, gateway: LlmGateway | None = None) -> None:
        self.store = store
        self.settings = settings
        self.gateway = gateway
        self.db = store.db

    def _resolve_scope(
        self, req: HandoffInput, fallback_cwd: str | None
    ) -> tuple[_Ctx, Any | None]:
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
            return _Ctx(repo=repo, branch=base_row["git_branch"]), base_row
        repo = resolve_repo(self.store, req.repo, req.cwd, fallback_cwd)
        branch, warnings = resolve_branch(req.branch, req.cwd or fallback_cwd)
        return _Ctx(repo=repo, branch=branch, warnings=list(warnings)), None

    def _populate_base_sections(
        self, h: Handoff, req: HandoffInput, ctx: _Ctx, base_row: Any
    ) -> None:
        msgs = self._active_messages(base_row["session_id"])
        h.base_session = self._base_session(base_row)
        h.objective = self._objective(base_row, msgs)
        h.current_state = self._current_state(msgs)
        h.open_items = self._open_items(msgs)
        h.next_steps = self._next_steps(msgs)
        if req.summary_mode == "llm":
            ctx.warnings.append(self._llm_summary(h, msgs))
        redacted_base = sum(int(m["redaction_count"]) for m in msgs)
        if redacted_base:
            ctx.warnings.append(f"{redacted_base} redacted secrets in this session")
        if base_row["branch_source"] != "native":
            ctx.warnings.append(f"inferred branch ({base_row['branch_source']})")
        if h.base_session.status == "live":
            ctx.warnings.append("base session is live")

    def build(self, req: HandoffInput, *, fallback_cwd: str | None = None) -> Handoff:
        ctx, base_row = self._resolve_scope(req, fallback_cwd)
        sessions = query_lookback_sessions(
            self.db,
            LookbackQuery(
                repo_id=ctx.repo.repo_id,
                branch=ctx.branch,
                agents=req.from_agents,
                base_row=base_row,
                lookback_sessions=req.lookback_sessions,
            ),
        )
        if base_row is None and sessions:
            base_row = sessions[0]
        if ctx.branch is None and base_row is not None:
            ctx.branch = base_row["git_branch"]
        lookback_ids = [s["session_id"] for s in sessions]
        h = Handoff(
            handoff_id=new_id("H"),
            generated_at=utcnow(),
            repo=HandoffRepo(repo_id=ctx.repo.repo_id, name=ctx.repo.name),
            branch=ctx.branch,
            branch_source=base_row["branch_source"] if base_row is not None else "unknown",
            sessions_considered=lookback_ids,
        )
        if base_row is None:
            ctx.warnings.append("no_sessions: no indexed sessions for this repository/branch")
        else:
            self._populate_base_sections(h, req, ctx, base_row)
        h.active_decisions, h.recently_superseded = query_decisions(
            self.db, ctx.repo.repo_id, ctx.branch
        )
        h.files_touched, h.recent_commands = query_activity(self.store, ctx.repo, lookback_ids)
        h.redacted_secrets = query_redactions(self.db, lookback_ids)
        h.warnings = ctx.warnings
        return self._finish(h, req)

    def _llm_summary(self, h: Handoff, msgs: Sequence[Any]) -> str:
        if self.gateway is None:
            return "llm_summary_unavailable: no LLM gateway; extractive sections kept"
        return rewrite_sections(h, msgs, self.gateway) or (
            "summary_mode=llm: sections 1, 2, and 8 rewritten by local model (citations validated)"
        )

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
            started_at=parse_dt(row["started_at"]),
            ended_at=parse_ts(row["ended_at"]),
            status="live" if live else "closed",
            active_messages=row["active_message_count"],
            discarded_messages=row["discarded_message_count"],
        )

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

    def _plan_open_items(self, msgs: Sequence[Any]) -> list[OpenItem]:
        for m in reversed(msgs):
            calls = [
                c for c in parse_calls(m["tool_calls_json"]) if c.get("canonical_kind") == "plan"
            ]
            if not any(_plan_entries(c.get("args_redacted") or {}) for c in calls):
                continue
            return [
                OpenItem(text=text, source="todo_tool", source_message_id=m["message_id"])
                for c in calls
                for text, status in _plan_entries(c.get("args_redacted") or {})
                if status is None or status.lower() not in _DONE
            ]
        return []

    def _open_items(self, msgs: Sequence[Any]) -> list[OpenItem]:
        items = self._plan_open_items(msgs)
        for m in reversed(msgs):
            if m["role"] == "assistant" and m["kind"] == "text" and (m["text"] or "").strip():
                break
            if m["role"] == "user" and m["kind"] == "text" and (m["text"] or "").strip():
                items.append(
                    OpenItem(
                        text=_clip(" ".join(m["text"].split()), MAX_STEP_CHARS),
                        source="user_request",
                        source_message_id=m["message_id"],
                    )
                )
                break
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
            md = render()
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
