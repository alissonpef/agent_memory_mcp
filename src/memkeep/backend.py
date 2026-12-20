"""``LocalBackend``: the tool operations over ``Services`` (PRD 5.7.4).

The MCP tools (``mcp_server/tools.py``), the REST API (``web/routes_api.py``) and the CLI call
this one object, so every surface behaves the same. ``HttpBackend`` (stdio shim) mirrors these
method names over the daemon's REST API.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from memkeep import __version__
from memkeep.backend_ops import (
    decision_history_op,
    decision_summary,
    forget_target,
    list_decisions_op,
    list_reviews_op,
    new_id,
    remember_note,
)
from memkeep.consolidate.apply import deterministic_decision_id
from memkeep.handoff.builder import HandoffBuilder
from memkeep.metrics import METRICS, SEARCH_LATENCY
from memkeep.models.decisions_api import (
    ConsolidateOutput,
    DecisionHistoryInput,
    DecisionHistoryOutput,
    ListDecisionsInput,
    ListDecisionsOutput,
    ListReviewsOutput,
    ReviewDecisionInput,
    ReviewDecisionOutput,
)
from memkeep.models.handoff import Handoff, HandoffInput
from memkeep.models.search import SearchRequest, SearchResponse
from memkeep.models.tools import (
    ContextMessage,
    ListSessionsInput,
    ListSessionsOutput,
    MemkeepToolError,
    MemoryStatus,
    RememberInput,
    RememberOutput,
    SessionContextInput,
    SessionContextOutput,
    SessionSummary,
)
from memkeep.parsers.registry import parser_versions
from memkeep.search.service import SearchRuntime, SearchService, resolve_branch, resolve_repo
from memkeep.services import Services
from memkeep.store.usage import Granularity, UsageQuery, query_usage_report
from memkeep.timeutil import parse_ts, to_iso, utcnow

__all__ = ["LocalBackend", "new_id", "session_summary"]

CONTEXT_TEXT_MAX = 2000


LIVE_SESSION_IDLE_S = 1800


def session_summary(row: Any) -> SessionSummary:
    idle = parse_ts(row["ended_at"]) or parse_ts(row["started_at"])
    live = (
        row["status"] == "live"
        and idle is not None
        and (utcnow() - idle).total_seconds() < LIVE_SESSION_IDLE_S
    )
    return SessionSummary(
        session_id=row["session_id"],
        agent=row["agent"],
        title=row["title"],
        started_at=parse_ts(row["started_at"]) or utcnow(),
        ended_at=parse_ts(row["ended_at"]),
        branch=row["git_branch"],
        branch_source=row["branch_source"],
        repo_id=row["repo_id"],
        status="live" if live else "closed",
        active_messages=row["active_message_count"],
        discarded_messages=row["discarded_message_count"],
        parent_session_id=row["parent_session_id"],
    )


class LocalBackend:
    """``degraded=True`` is the shim's read-only fallback (daemon down): lexical search over
    SQLite ``mode=ro``, no embedder, and writes fail with ``DAEMON_UNAVAILABLE`` (PRD 5.1)."""

    def __init__(
        self, services: Services, *, fallback_cwd: str | None = None, degraded: bool = False
    ) -> None:
        self.svc = services
        self.fallback_cwd = fallback_cwd if fallback_cwd is not None else str(Path.cwd())
        self.degraded = degraded
        self._search: SearchService | None = None

    @property
    def search_service(self) -> SearchService:
        if self._search is None:
            rt = SearchRuntime(
                vectors=None if self.degraded else self.svc.vectors,
                embedder=None if self.degraded else self.svc.embedder,
                reranker_factory=self.svc.make_reranker,
            )
            self._search = SearchService(
                self.svc.store,
                self.svc.settings,
                rt,
                degraded=self.degraded,
            )
        return self._search

    # ------------------------------------------------------------------ read tools
    def search(self, req: SearchRequest) -> SearchResponse:
        t0 = time.perf_counter()
        res = self.search_service.search(req, fallback_cwd=self.fallback_cwd)
        METRICS.observe(
            SEARCH_LATENCY,
            (time.perf_counter() - t0) * 1000,
            mode=res.mode_used + ("+rerank" if res.reranked else ""),
        )
        return res

    def handoff(self, req: HandoffInput) -> Handoff:
        gateway = self.svc.gateway if req.summary_mode == "llm" and not self.degraded else None
        out = HandoffBuilder(self.svc.store, self.svc.settings, gateway).build(
            req, fallback_cwd=self.fallback_cwd
        )
        out.degraded = self.degraded
        return out

    def repos(self) -> list[dict[str, Any]]:
        rows = self.svc.store.db.query(
            """SELECT r.repo_id, r.name, r.root_path, r.remote_url, r.is_confidential,
                      r.allow_cloud_llm,
                      (SELECT COUNT(*) FROM sessions s
                       WHERE s.repo_id = r.repo_id AND s.tombstoned = 0
                         AND s.parent_session_id IS NULL AND s.agent != 'manual'
                         AND s.format_version != 'placeholder') AS sessions,
                      (SELECT COUNT(*) FROM decisions d WHERE d.repo_id = r.repo_id) AS decisions
               FROM repos r ORDER BY r.name, r.repo_id"""
        )
        return [
            {
                **dict(r),
                "is_confidential": bool(r["is_confidential"]),
                "allow_cloud_llm": bool(r["allow_cloud_llm"]),
            }
            for r in rows
        ]

    def branches(self, repo: str | None = None) -> list[str]:
        """Distinct non-empty git branches, optionally scoped to one repository."""
        repo_id: str | None = None
        if repo and repo != "__all__":
            try:
                repo_id = resolve_repo(self.svc.store, repo, None, None).repo_id
            except MemkeepToolError:
                return []
        sql = (
            "SELECT DISTINCT git_branch FROM sessions "
            "WHERE tombstoned = 0 AND git_branch IS NOT NULL AND git_branch != ''"
        )
        params: list[Any] = []
        if repo_id is not None:
            sql += " AND repo_id = ?"
            params.append(repo_id)
        sql += " ORDER BY git_branch"
        return [r[0] for r in self.svc.store.db.query(sql, params)]

    def list_sessions(self, req: ListSessionsInput) -> ListSessionsOutput:
        store = self.svc.store
        repo = resolve_repo(store, req.repo, req.cwd, self.fallback_cwd)
        branch, warnings = resolve_branch(req.branch, req.cwd or self.fallback_cwd)
        sql = (
            "SELECT * FROM sessions WHERE repo_id = ? AND tombstoned = 0 "
            "AND format_version != 'placeholder'"
        )
        params: list[Any] = [repo.repo_id]
        if branch:
            sql += " AND git_branch = ?"
            params.append(branch)
        if req.agents:
            sql += f" AND agent IN ({', '.join('?' for _ in req.agents)})"
            params.extend(req.agents)
        if req.since:
            sql += " AND COALESCE(ended_at, started_at) >= ?"
            params.append(to_iso(req.since))
        sql += " ORDER BY COALESCE(ended_at, started_at) DESC LIMIT ?"
        params.append(req.limit)
        rows = store.db.query(sql, params)
        return ListSessionsOutput(
            sessions=[session_summary(r) for r in rows], warnings=warnings, degraded=self.degraded
        )

    def session_context(self, req: SessionContextInput) -> SessionContextOutput:
        store = self.svc.store
        row = store.get_session(req.session_id)
        if row is None or row["tombstoned"]:
            raise MemkeepToolError("SESSION_NOT_FOUND", f"session not found: {req.session_id}")
        sql = "SELECT * FROM messages WHERE session_id = ? AND kind != 'meta'"
        if not req.include_discarded:
            sql += " AND is_active_branch = 1"
        sql += " ORDER BY source_offset, source_line, message_id"
        msgs = store.db.query(sql, (req.session_id,))
        if req.around_message_id:
            idx = next(
                (i for i, m in enumerate(msgs) if m["message_id"] == req.around_message_id), None
            )
            if idx is None:
                raise MemkeepToolError(
                    "INVALID_ARGUMENT", "around_message_id is not in this session"
                )
            half = req.window // 2
            start = max(0, idx - half)
            msgs = msgs[start : start + req.window]
        else:
            msgs = msgs[-req.window :]
        out = []
        for m in msgs:
            text = m["text"] or ""
            if len(text) > CONTEXT_TEXT_MAX:
                text = text[:CONTEXT_TEXT_MAX] + "…"
            calls = json.loads(m["tool_calls_json"]) if m["tool_calls_json"] else []
            out.append(
                ContextMessage(
                    message_id=m["message_id"],
                    role=m["role"],
                    kind=m["kind"],
                    ts=parse_ts(m["ts"]) or utcnow(),
                    text=text,
                    is_active_branch=bool(m["is_active_branch"]),
                    tool_calls=[c for c in calls if not c.get("echo")],
                )
            )
        return SessionContextOutput(
            session=session_summary(row), messages=out, degraded=self.degraded
        )

    def status(self) -> MemoryStatus:
        counts = self.svc.store.counts()
        last = parse_ts(counts.pop("last_ingest_at"))
        return MemoryStatus(
            daemon="degraded" if self.degraded else "up",
            last_ingest_at=last,
            index_lag_seconds=round((utcnow() - last).total_seconds(), 1) if last else None,
            offline=self.svc.settings.privacy.offline,
            llm_provider=self.svc.settings.llm.provider,
            embedder=self.svc._embedder.model_slug if self.svc._embedder is not None else None,
            versions={
                "memkeep": __version__,
                **{f"parser:{k}": v for k, v in parser_versions().items()},
            },
            **counts,
        )

    def list_decisions(self, req: ListDecisionsInput) -> ListDecisionsOutput:
        return list_decisions_op(self.svc, self.fallback_cwd, req, degraded=self.degraded)

    def decision_history(self, req: DecisionHistoryInput) -> DecisionHistoryOutput:
        return decision_history_op(self.svc, self.fallback_cwd, req)

    def list_reviews(self, status: str = "open") -> ListReviewsOutput:
        return list_reviews_op(self.svc, status)

    def update_repo(
        self,
        repo_id: str,
        *,
        is_confidential: bool | None = None,
        allow_cloud_llm: bool | None = None,
    ) -> dict[str, Any]:
        """Privacy flags of a repo (PRD 5.12 policy). Cloud LLM needs both: not confidential and
        explicitly allowed; the schema CHECK forbids the combination confidential + cloud."""
        self._writable()
        row = self.svc.db.query_one("SELECT * FROM repos WHERE repo_id = ?", (repo_id,))
        if row is None:
            raise MemkeepToolError("REPO_NOT_FOUND", f"repo not found: {repo_id}")
        conf = bool(row["is_confidential"]) if is_confidential is None else is_confidential
        cloud = bool(row["allow_cloud_llm"]) if allow_cloud_llm is None else allow_cloud_llm
        if conf and cloud:
            raise MemkeepToolError(
                "INVALID_ARGUMENT", "a confidential repository cannot allow cloud LLM"
            )
        self.svc.store.update_repo_flags(repo_id, is_confidential=conf, allow_cloud_llm=cloud)
        return {"repo_id": repo_id, "is_confidential": conf, "allow_cloud_llm": cloud}

    def ops_summary(self) -> dict[str, Any]:
        """What the ``/status`` page shows beyond the counters: only codes, ids and counts."""
        db = self.svc.db
        files = [
            {"agent": r["agent"], "name": Path(r["path"]).name, "code": r["last_error_code"]}
            for r in db.query(
                "SELECT agent, path, last_error_code FROM ingest_files WHERE status = 'error' "
                "ORDER BY last_ingested_at DESC LIMIT 10"
            )
        ]
        llm = [
            dict(r)
            for r in db.query(
                "SELECT provider, purpose, status, COUNT(*) AS n FROM llm_calls "
                "GROUP BY provider, purpose, status ORDER BY n DESC LIMIT 20"
            )
        ]
        return {
            "files_in_error": files,
            "llm_calls": llm,
            "open_reviews": int(
                db.scalar("SELECT COUNT(*) FROM review_queue WHERE status = 'open'") or 0
            ),
            "consolidation": {
                r["status"]: r["n"]
                for r in db.query(
                    "SELECT status, COUNT(*) AS n FROM consolidation_state GROUP BY status"
                )
            },
            "metrics": METRICS.snapshot(),
        }

    def consolidation_plan(
        self, repo: str | None = None, session_id: str | None = None, limit: int | None = None
    ) -> list[str]:
        """Sessions a consolidation run would process, oldest conclusion first."""
        cons = self.svc.consolidator
        if session_id:
            if self.svc.store.get_session(session_id) is None:
                raise MemkeepToolError("SESSION_NOT_FOUND", f"session not found: {session_id}")
            return [session_id]
        repo_id = (
            resolve_repo(self.svc.store, repo, None, self.fallback_cwd).repo_id if repo else None
        )
        plan: list[str] = cons.sessions_to_consolidate(repo_id)
        return plan[:limit] if limit else plan

    def consolidate(
        self, repo: str | None = None, session_id: str | None = None, limit: int | None = None
    ) -> ConsolidateOutput:
        """Consolidate synchronously (CLI without a daemon). A rate limit leaves the session
        ``pending``: running the command again resumes it from its checkpoint."""
        self._writable()
        results: list[dict[str, Any]] = []
        for sid in self.consolidation_plan(repo, session_id, limit):
            try:
                run = self.svc.consolidator.run(sid)
            except MemkeepToolError as exc:
                results.append({"session_id": sid, "status": "blocked", "error": exc.code})
                continue
            results.append(
                {
                    "session_id": sid,
                    "status": run.status,
                    "stats": run.stats,
                    "discards": run.discards,
                    "open_reviews": run.open_reviews,
                    "retry_after_s": run.retry_after_s,
                }
            )
            if run.status == "pending" and run.retry_after_s:
                break  # the quota is spent: the rest would only wait
        return ConsolidateOutput(results=results)

    def consolidate_async(
        self, repo: str | None = None, session_id: str | None = None, limit: int | None = None
    ) -> ConsolidateOutput:
        """``202``: validate, queue and run in a background thread (the daemon's path)."""
        self._writable()
        plan = self.consolidation_plan(repo, session_id, limit)

        def work() -> None:
            try:
                self.consolidate(repo, session_id, limit)
            except Exception:
                logging.getLogger(__name__).exception("background consolidation failed")

        if plan:
            threading.Thread(target=work, name="consolidate", daemon=True).start()
        return ConsolidateOutput(queued=plan)

    def review_decision(self, inp: ReviewDecisionInput) -> ReviewDecisionOutput:
        self._writable()
        row = self.svc.db.query_one(
            "SELECT payload FROM review_queue WHERE review_id = ?", (inp.review_id,)
        )
        if row is None:
            raise MemkeepToolError("DECISION_NOT_FOUND", f"review not found: {inp.review_id}")
        payload = json.loads(row["payload"])
        edits = inp.patch.model_dump(exclude_none=True) if inp.patch else None
        run = self.svc.consolidator.review(inp.review_id, inp.action, edits)
        status = self.svc.db.query_one(
            "SELECT status FROM review_queue WHERE review_id = ?", (inp.review_id,)
        )
        made = self.svc.decisions.get(
            deterministic_decision_id(payload["thread"], payload["cand_idx"])
        )
        return ReviewDecisionOutput(
            review_id=inp.review_id,
            status=status["status"] if status is not None else "accepted",
            run_status=run.status,
            decision=decision_summary(self.svc, made, evidence=True) if made is not None else None,
            open_reviews=run.open_reviews,
        )

    # ------------------------------------------------------------------ write tools
    def _writable(self) -> None:
        if self.degraded:
            raise MemkeepToolError(
                "DAEMON_UNAVAILABLE", "the daemon is down: memkeep is read-only right now"
            )

    def remember(
        self,
        inp: RememberInput,
        *,
        decision_id: str | None = None,
        at: str | None = None,
    ) -> RememberOutput:
        """Store a note or decision typed by the user/agent. ``decision_id`` and ``at`` are
        internal overrides (tests and imports); the MCP schema does not expose them."""
        self._writable()
        return remember_note(self.svc, self.fallback_cwd, inp, decision_id=decision_id, at=at)

    def forget(self, *, session_id: str | None = None, repo: str | None = None) -> dict[str, int]:
        """Delete a session or a whole repo and tombstone it so it is never re-ingested."""
        self._writable()
        return forget_target(self.svc, session_id=session_id, repo=repo)

    def token_usage(
        self,
        *,
        granularity: Granularity = "day",
        repo_id: str | None = None,
        agent: str | None = None,
        model: str | None = None,
        include_sidechains: bool = True,
    ) -> dict[str, Any]:
        """Aggregate per-call token usage by time bucket, repo, agent, and model."""
        return query_usage_report(
            self.svc.db,
            UsageQuery(
                granularity=granularity,
                repo_id=repo_id,
                agent=agent,
                model=model,
                include_sidechains=include_sidechains,
            ),
        )
