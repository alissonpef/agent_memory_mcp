"""``LocalBackend``: the tool operations over ``Services`` (PRD 5.7.4).

The MCP tools (``mcp_server/tools.py``), the REST API (``web/routes_api.py``) and the CLI call
this one object, so every surface behaves the same. ``HttpBackend`` (stdio shim) mirrors these
method names over the daemon's REST API.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Sequence
from typing import Any

from memkeep.daemon import Services
from memkeep.metrics import METRICS, SEARCH_LATENCY
from memkeep.models.canonical import Agent, make_message_id, make_session_id
from memkeep.models.decisions import TOPIC_PATTERN, slugify_topic
from memkeep.models.decisions_api import (
    ConsolidateOutput,
    DecisionHistoryInput,
    DecisionHistoryOutput,
    DecisionSummary,
    EvidenceRef,
    HistoryItem,
    ListDecisionsInput,
    ListDecisionsOutput,
    ListReviewsOutput,
    ReviewDecisionInput,
    ReviewDecisionOutput,
    ReviewItem,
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
from memkeep.search.service import SearchService, resolve_branch, resolve_repo
from memkeep.store.vectors import CHUNKS_PREFIX, DECISIONS_PREFIX, collection_name
from memkeep.timeutil import parse_ts, to_iso, utcnow

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CONTEXT_TEXT_MAX = 2000


def new_id(prefix: str) -> str:
    """ULID-style id: 48-bit milliseconds + 80 random bits, Crockford base32 (sortable)."""
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return f"{prefix}-{''.join(reversed(chars))}"


def session_summary(row: Any) -> SessionSummary:
    idle = parse_ts(row["ended_at"]) or parse_ts(row["started_at"])
    live = row["status"] == "live" and idle is not None and (utcnow() - idle).total_seconds() < 1800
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
        self.fallback_cwd = fallback_cwd if fallback_cwd is not None else os.getcwd()
        self.degraded = degraded
        self._search: SearchService | None = None

    @property
    def search_service(self) -> SearchService:
        if self._search is None:
            self._search = SearchService(
                self.svc.store,
                self.svc.settings,
                vectors=None if self.degraded else self.svc.vectors,
                embedder=None if self.degraded else self.svc.embedder,
                reranker_factory=self.svc.make_reranker,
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
        from memkeep.handoff.builder import HandoffBuilder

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
        from memkeep import __version__
        from memkeep.parsers.registry import parser_versions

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

    # ------------------------------------------------------------------ decisions (v1)
    def _summary(self, row: Any, *, evidence: bool = False) -> DecisionSummary:
        store = self.svc.decisions
        links = self.svc.db.query(
            "SELECT dst_decision_id FROM decision_links "
            "WHERE src_decision_id = ? AND relation = 'supersedes' ORDER BY dst_decision_id",
            (row["decision_id"],),
        )
        refs = (
            [
                EvidenceRef(
                    message_id=e["message_id"],
                    session_id=e["session_id"],
                    agent=e["agent"],
                    ts=parse_ts(e["ts"]),
                    quote=e["quote"],
                )
                for e in store.evidence(row["decision_id"])
            ]
            if evidence
            else []
        )
        return DecisionSummary(
            decision_id=row["decision_id"],
            repo_id=row["repo_id"],
            branch=row["branch"],
            topic=row["topic"],
            title=row["title"],
            statement=row["statement"],
            rationale=row["rationale"],
            status=row["status"],
            valid_from=parse_ts(row["valid_from"]) or utcnow(),
            valid_to=parse_ts(row["valid_to"]),
            superseded_by=row["superseded_by"],
            supersedes=[r[0] for r in links],
            confidence=row["confidence"],
            created_by=row["created_by"],
            evidence=refs,
        )

    def list_decisions(self, req: ListDecisionsInput) -> ListDecisionsOutput:
        store = self.svc.store
        repo = resolve_repo(store, req.repo, req.cwd, self.fallback_cwd)
        branch, _ = resolve_branch(req.branch, req.cwd or self.fallback_cwd)
        statuses = (
            ("active", "superseded", "retracted", "pending_review")
            if req.status == "all"
            else (req.status,)
        )
        topic = slugify_topic(req.topic) if req.topic else None
        rows = self.svc.decisions.list_for_repo(
            repo.repo_id, statuses=statuses, branch=branch, topic=topic, limit=req.limit
        )
        return ListDecisionsOutput(
            repo_id=repo.repo_id,
            decisions=[self._summary(r) for r in rows],
            degraded=self.degraded,
        )

    def decision_history(self, req: DecisionHistoryInput) -> DecisionHistoryOutput:
        db = self.svc.db
        if req.decision_id:
            start = self.svc.decisions.get(req.decision_id)
            if start is None:
                raise MemkeepToolError(
                    "DECISION_NOT_FOUND", f"decision not found: {req.decision_id}"
                )
            repo_id, topic = start["repo_id"], start["topic"]
            ids = self._lineage(start["decision_id"])
            rows: Sequence[Any] = [self.svc.decisions.get(i) for i in ids]
        else:
            repo = resolve_repo(self.svc.store, req.repo, req.cwd, self.fallback_cwd)
            topic = slugify_topic(req.topic or "")
            repo_id = repo.repo_id
            rows = db.query(
                "SELECT * FROM decisions WHERE repo_id = ? AND topic = ? "
                "ORDER BY valid_from, decision_id",
                (repo_id, topic),
            )
            if not rows:
                raise MemkeepToolError("DECISION_NOT_FOUND", f"no decisions for topic: {topic}")
        found = sorted(
            (r for r in rows if r is not None), key=lambda r: (r["valid_from"], r["decision_id"])
        )
        in_chain = [r["decision_id"] for r in found]
        marks = ", ".join("?" for _ in in_chain)
        links = db.query(
            f"SELECT src_decision_id AS src, dst_decision_id AS dst, relation FROM decision_links "
            f"WHERE src_decision_id IN ({marks}) AND dst_decision_id IN ({marks})",
            [*in_chain, *in_chain],
        )
        chain: list[HistoryItem] = []
        for i, r in enumerate(found):
            earlier = set(in_chain[:i])
            rels = {
                x["relation"] for x in links if x["src"] == r["decision_id"] and x["dst"] in earlier
            }
            relation = next(
                (k for k in ("supersedes", "refines", "conflicts", "duplicates") if k in rels),
                "origin",
            )
            summary = self._summary(r, evidence=True)
            chain.append(HistoryItem(decision=summary, relation=relation, at=summary.valid_from))
        return DecisionHistoryOutput(
            repo_id=repo_id, topic=topic, chain=chain, mermaid=_mermaid(chain, links)
        )

    def _lineage(self, decision_id: str) -> list[str]:
        """Ancestors (what it superseded, transitively) and successors (``superseded_by``)."""
        db = self.svc.db
        seen: set[str] = set()
        stack = [decision_id]
        while stack:  # backwards
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(
                r[0]
                for r in db.query(
                    "SELECT dst_decision_id FROM decision_links "
                    "WHERE src_decision_id = ? AND relation = 'supersedes'",
                    (cur,),
                )
            )
        cur_id: str | None = decision_id
        while cur_id:  # forwards
            row = self.svc.decisions.get(cur_id)
            nxt = row["superseded_by"] if row is not None else None
            if nxt is None or nxt in seen:
                break
            seen.add(nxt)
            cur_id = nxt
        return list(seen)

    def list_reviews(self, status: str = "open") -> ListReviewsOutput:
        sql = "SELECT * FROM review_queue"
        params: tuple[Any, ...] = ()
        if status != "all":
            sql += " WHERE status = ?"
            params = (status,)
        items = []
        for r in self.svc.db.query(sql + " ORDER BY created_at, review_id", params):
            p = json.loads(r["payload"])
            cand, j = p.get("candidate", {}), p.get("judgement") or {}
            existing = self.svc.decisions.get(j["existing_id"]) if j.get("existing_id") else None
            items.append(
                ReviewItem(
                    review_id=r["review_id"],
                    kind=r["kind"],
                    status=r["status"],
                    created_at=parse_ts(r["created_at"]) or utcnow(),
                    session_id=p.get("session_id"),
                    topic=cand.get("topic", ""),
                    title=cand.get("title", ""),
                    statement=cand.get("statement", ""),
                    quotes=list(cand.get("quotes") or []),
                    relation=j.get("relation"),
                    existing_decision_id=j.get("existing_id"),
                    existing_title=existing["title"] if existing is not None else None,
                    confidence=j.get("confidence"),
                )
            )
        return ListReviewsOutput(reviews=items)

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
            {"agent": r["agent"], "name": os.path.basename(r["path"]), "code": r["last_error_code"]}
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
        from memkeep.consolidate.apply import deterministic_decision_id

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
            decision=self._summary(made, evidence=True) if made is not None else None,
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
        store = self.svc.store
        repo = resolve_repo(store, inp.repo, inp.cwd, self.fallback_cwd)
        branch = None
        if inp.branch:
            branch, _ = resolve_branch(inp.branch, inp.cwd or self.fallback_cwd)
        if inp.kind == "decision" and not inp.topic:
            raise MemkeepToolError("INVALID_ARGUMENT", "topic is required when kind is decision")
        topic = slugify_topic(inp.topic) if inp.topic else None
        if topic is not None and not re.match(TOPIC_PATTERN, topic):
            raise MemkeepToolError("INVALID_ARGUMENT", "invalid topic")
        red = self.svc.redactor.redact(inp.text)
        title_red = self.svc.redactor.redact(inp.title).text if inp.title else None
        ts = at or to_iso(utcnow())
        session_id = make_session_id(Agent.MANUAL, repo.repo_id)
        native = new_id("N")
        message_id = make_message_id(Agent.MANUAL, repo.repo_id, native)
        superseded: list[str] = []
        with store.db.tx():
            for old in inp.supersedes:
                row = self.svc.decisions.get(old)
                if row is None or row["repo_id"] != repo.repo_id:
                    raise MemkeepToolError(
                        "DECISION_NOT_FOUND", f"decision not found in this repo: {old}"
                    )
                if row["status"] != "active":
                    raise MemkeepToolError("INVALID_ARGUMENT", f"decision {old} is not active")
            store.upsert_session(
                {
                    "session_id": session_id,
                    "native_session_id": repo.repo_id,
                    "agent": Agent.MANUAL.value,
                    "title": f"Notas manuais — {repo.name}",
                    "started_at": ts,
                    "ended_at": ts,
                    "repo_id": repo.repo_id,
                    "format_version": "manual",
                    "branch_source": "unknown",
                }
            )
            order = int(
                store.db.scalar("SELECT COUNT(*) FROM messages WHERE session_id = ?", (session_id,))
            )
            store.upsert_messages(
                [
                    {
                        "message_id": message_id,
                        "native_id": native,
                        "session_id": session_id,
                        "agent": Agent.MANUAL.value,
                        "role": "user",
                        "kind": "text",
                        "ts": ts,
                        "text": str(red.text) if not title_red else f"{title_red}\n{red.text}",
                        "raw_type": f"manual/{inp.kind}",
                        "is_active_branch": 1,
                        "is_sidechain": 0,
                        "inherited": 0,
                        "git_branch": branch,
                        "source_offset": order,
                        "source_line": order,
                        "redaction_count": red.count,
                    }
                ]
            )
            store.insert_redaction_events(
                [(message_id, f.rule_id, f.fingerprint, "text") for f in red.findings]
            )
            result_id = message_id
            status = "stored"
            if inp.kind == "decision":
                assert topic is not None
                did = decision_id or new_id("D")
                title = (str(title_red) if title_red else str(red.text).splitlines()[0])[:120]
                self.svc.decisions.insert(
                    {
                        "decision_id": did,
                        "repo_id": repo.repo_id,
                        "branch": branch,
                        "topic": topic,
                        "title": title,
                        "statement": str(red.text),
                        "rationale": None,
                        "alternatives": [],
                        "status": "active",
                        "valid_from": ts,
                        "confidence": 1.0,
                        "created_by": "manual",
                    },
                    [(message_id, str(red.text)[:300])],
                )
                for old in inp.supersedes:
                    self.svc.decisions.supersede(old, did, ts, created_by="manual")
                    superseded.append(old)
                result_id, status = did, "active"
            self.svc.pipeline.rechunk(session_id)
        return RememberOutput(
            id=result_id, status=status, superseded=superseded, redactions=red.count
        )

    def forget(self, *, session_id: str | None = None, repo: str | None = None) -> dict[str, int]:
        """Delete a session or a whole repo and tombstone it so it is never re-ingested."""
        self._writable()
        store = self.svc.store
        if session_id:
            row = store.get_session(session_id)
            if row is None:
                raise MemkeepToolError("SESSION_NOT_FOUND", f"session not found: {session_id}")
            sessions = [session_id]
            tomb = [("session", session_id)]
            repo_id = None
        elif repo:
            r = resolve_repo(store, repo, None)
            repo_id = r.repo_id
            sessions = [
                x[0]
                for x in store.db.query(
                    "SELECT session_id FROM sessions WHERE repo_id = ?", (repo_id,)
                )
            ]
            tomb = [("repo", repo_id)]
        else:
            raise MemkeepToolError("INVALID_ARGUMENT", "pass session_id or repo")
        # vectors to drop, per collection: every model a row was embedded with (embedded_model),
        # so nothing stays in Chroma even if the embedder was never loaded in this process
        drop: dict[str, list[str]] = {}
        stats = {"sessions": 0, "messages": 0, "chunks": 0, "decisions": 0}
        with store.db.tx():
            for sid in sessions:
                crows = store.db.query(
                    "SELECT chunk_id, embedded_model FROM chunks WHERE session_id = ?", (sid,)
                )
                chunk_ids = [x[0] for x in crows]
                for cid, model in crows:
                    if model:
                        drop.setdefault(collection_name(CHUNKS_PREFIX, model), []).append(cid)
                mids = [
                    x[0]
                    for x in store.db.query(
                        "SELECT message_id FROM messages WHERE session_id = ?", (sid,)
                    )
                ]
                store.db.executemany(
                    "DELETE FROM decision_evidence WHERE message_id = ?", [(m,) for m in mids]
                )
                store.db.executemany(
                    "DELETE FROM redaction_events WHERE message_id = ?", [(m,) for m in mids]
                )
                stats["messages"] += len(mids)
                stats["chunks"] += len(chunk_ids)
                store.db.execute("DELETE FROM chunks WHERE session_id = ?", (sid,))
                store.db.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
                store.db.execute(
                    "UPDATE sessions SET parent_session_id = NULL WHERE parent_session_id = ?",
                    (sid,),
                )
                store.db.execute("DELETE FROM sessions WHERE session_id = ?", (sid,))
                stats["sessions"] += 1
            orows = store.db.query(
                "SELECT decision_id, embedded_model FROM decisions d WHERE NOT EXISTS "
                "(SELECT 1 FROM decision_evidence e WHERE e.decision_id = d.decision_id)"
                + (" OR d.repo_id = ?" if repo_id else ""),
                (repo_id,) if repo_id else (),
            )
            orphan = [x[0] for x in orows]
            for did, model in orows:
                if model:
                    drop.setdefault(collection_name(DECISIONS_PREFIX, model), []).append(did)
            store.db.executemany(
                "UPDATE decisions SET superseded_by = NULL, status = 'retracted' "
                "WHERE superseded_by = ?",
                [(d,) for d in orphan],
            )
            store.db.executemany(
                "DELETE FROM decisions WHERE decision_id = ?", [(d,) for d in orphan]
            )
            stats["decisions"] = len(orphan)
            if repo_id:
                store.db.execute("DELETE FROM repo_aliases WHERE repo_id = ?", (repo_id,))
                store.db.execute("DELETE FROM repos WHERE repo_id = ?", (repo_id,))
            for kind, key in tomb:
                store.add_tombstone(kind, key)
        for collection, ids in drop.items():
            self.svc.vectors.delete(collection, ids)
        return stats


def _node(decision_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", decision_id)


def _label(text: str) -> str:
    return text.replace('"', "'").replace("\n", " ")[:60]


def _mermaid(chain: list[HistoryItem], links: list[Any]) -> str:
    """``flowchart LR``; ``old --> new`` means *old was superseded by new* (D-032)."""
    lines = ["flowchart LR"]
    for item in chain:
        d = item.decision
        lines.append(f'  {_node(d.decision_id)}["{_label(d.title)} ({d.status})"]')
    for link in links:
        src, dst, rel = _node(link["src"]), _node(link["dst"]), link["relation"]
        if rel == "supersedes":
            lines.append(f"  {dst} --> {src}")
        else:
            lines.append(f"  {dst} -.->|{rel}| {src}")
    return "\n".join(lines)
