"""Runs the consolidation graph per session and keeps ``consolidation_state`` (PRD 5.9, 5.12).

Status meaning: ``pending`` = stopped on a rate limit or waiting for a human review (resume with
``run`` / ``review``); ``running``; ``done``; ``failed`` (provider error, retried on the next run);
``skipped_policy`` (policy forbids the configured provider for this repo; ``run`` raises
``CLOUD_LLM_BLOCKED`` so the caller sees it).
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langgraph.types import Command

from memkeep.consolidate.graph import ConsolidationGraph
from memkeep.llm.gateway import LlmCallError, LlmGateway
from memkeep.llm.policy import PolicyBlockedError
from memkeep.llm.ratelimit import RateLimitedError
from memkeep.models.tools import MemkeepToolError
from memkeep.timeutil import to_iso, utcnow

if TYPE_CHECKING:
    from memkeep.services import Services

RECURSION_LIMIT = 2000


@dataclass
class RunResult:
    session_id: str
    status: str  # done | pending | failed | skipped_policy | nothing_to_do
    stats: dict[str, int] = field(default_factory=dict)
    discards: dict[str, int] = field(default_factory=dict)
    open_reviews: list[str] = field(default_factory=list)
    retry_after_s: float | None = None


class Consolidator:
    def __init__(
        self,
        svc: Services,
        gateway: LlmGateway | None = None,
        *,
        checkpoint_path: Path | None = None,
    ) -> None:
        self.svc = svc
        self.db = svc.db
        self.gateway = gateway or LlmGateway(svc.settings, svc.db)
        self.graph = ConsolidationGraph(svc, self.gateway, checkpoint_path=checkpoint_path)
        self._lock = threading.RLock()

    def close(self) -> None:
        self.graph.close()

    # ------------------------------------------------------------------ state table
    def _state(self, session_id: str) -> Any:
        return self.db.query_one(
            "SELECT * FROM consolidation_state WHERE session_id = ?", (session_id,)
        )

    def _set_state(
        self, session_id: str, status: str, *, thread: str | None = None, last_ts: str | None = None
    ) -> None:
        self.db.execute(
            """INSERT INTO consolidation_state(session_id, last_message_ts, langgraph_thread,
                   status, updated_at) VALUES (?,?,?,?,?)
               ON CONFLICT(session_id) DO UPDATE SET status = excluded.status,
                   updated_at = excluded.updated_at,
                   langgraph_thread = COALESCE(excluded.langgraph_thread, langgraph_thread),
                   last_message_ts = COALESCE(excluded.last_message_ts, last_message_ts)""",
            (session_id, last_ts, thread, status, to_iso(utcnow())),
        )

    def _last_ts(self, session_id: str) -> str | None:
        value = self.db.scalar(
            "SELECT MAX(ts) FROM messages WHERE session_id = ? AND is_active_branch = 1 "
            "AND inherited = 0 AND is_sidechain = 0",
            (session_id,),
        )
        return str(value) if value else None

    # ------------------------------------------------------------------ public API
    def sessions_to_consolidate(self, repo_id: str | None = None) -> list[str]:
        """Main sessions of a repo that are new, changed since the last run, or unfinished."""
        sql = (
            "SELECT s.session_id FROM sessions s LEFT JOIN consolidation_state c "
            "ON c.session_id = s.session_id WHERE s.tombstoned = 0 AND s.repo_id IS NOT NULL "
            "AND s.parent_session_id IS NULL AND s.is_sidechain = 0 AND s.agent != 'manual' "
            "AND s.format_version != 'placeholder' AND s.active_message_count > 0 "
            "AND (c.session_id IS NULL OR c.status IN ('pending', 'running', 'failed') "
            "OR c.last_message_ts IS NULL OR c.last_message_ts < "
            "(SELECT MAX(m.ts) FROM messages m WHERE m.session_id = s.session_id "
            "AND m.is_active_branch = 1 AND m.inherited = 0 AND m.is_sidechain = 0))"
        )
        params: list[Any] = []
        if repo_id:
            sql += " AND s.repo_id = ?"
            params.append(repo_id)
        # Oldest conclusion first: a session that started early but kept going (a long-running
        # one) must not be judged before the older decisions that a shorter session settled.
        order = (
            " ORDER BY (SELECT MAX(m.ts) FROM messages m WHERE m.session_id = s.session_id "
            "AND m.is_active_branch = 1 AND m.inherited = 0 AND m.is_sidechain = 0), s.session_id"
        )
        return [r[0] for r in self.db.query(sql + order, params)]

    def run(self, session_id: str) -> RunResult:
        """Consolidate one session; resumes an unfinished run of the same content."""
        with self._lock:
            row = self.svc.store.get_session(session_id)
            if row is None or row["repo_id"] is None:
                raise MemkeepToolError("SESSION_NOT_FOUND", f"session not found: {session_id}")
            last_ts = self._last_ts(session_id)
            if last_ts is None:
                return RunResult(session_id, "nothing_to_do")
            prev = self._state(session_id)
            thread = f"{session_id}@{last_ts}"
            resume = (
                prev is not None
                and prev["langgraph_thread"] == thread
                and prev["status"] in ("pending", "running", "failed")
            )
            if prev is not None and prev["langgraph_thread"] == thread and prev["status"] == "done":
                return RunResult(session_id, "nothing_to_do")
            since = (
                prev["last_message_ts"] if prev is not None and prev["status"] == "done" else None
            )
            self._set_state(session_id, "running", thread=thread, last_ts=last_ts)
            if resume:
                return self._drive(session_id, thread, None)
            initial = {
                "session_id": session_id,
                "repo_id": row["repo_id"],
                "thread": thread,
                "since": since,
                "branch": row["git_branch"],
                "discards": [],
            }
            return self._drive(session_id, thread, initial)

    def review(self, review_id: str, action: str, edits: dict[str, Any] | None = None) -> RunResult:
        """Resolve a queued review (``accept`` | ``edit`` | ``reject``) and resume its thread."""
        with self._lock:
            row = self.db.query_one("SELECT * FROM review_queue WHERE review_id = ?", (review_id,))
            if row is None:
                raise MemkeepToolError("DECISION_NOT_FOUND", f"review not found: {review_id}")
            if row["status"] != "open":
                raise MemkeepToolError("INVALID_ARGUMENT", "review is already resolved")
            if action not in ("accept", "edit", "reject"):
                raise MemkeepToolError("INVALID_ARGUMENT", "action must be accept, edit or reject")
            payload = json.loads(row["payload"])
            session_id, thread = payload["session_id"], payload["thread"]
            self._set_state(session_id, "running", thread=thread)
            return self._drive(
                session_id, thread, Command(resume={"action": action, "edits": edits})
            )

    # ------------------------------------------------------------------ driver
    def _drive(self, session_id: str, thread: str, graph_input: Any) -> RunResult:
        cfg: Any = {"configurable": {"thread_id": thread}, "recursion_limit": RECURSION_LIMIT}
        try:
            self.graph.app.invoke(graph_input, cfg)
        except PolicyBlockedError:
            self._set_state(session_id, "skipped_policy")
            raise
        except RateLimitedError as exc:
            self._set_state(session_id, "pending")
            return self._result(session_id, thread, "pending", retry_after=exc.retry_after_s)
        except LlmCallError:
            self._set_state(session_id, "failed")
            return self._result(session_id, thread, "failed")
        snap = self.graph.app.get_state(cfg)
        if snap.next:  # interrupted: waiting for a human review
            self._set_state(session_id, "pending")
            return self._result(session_id, thread, "pending", snapshot=snap)
        self._set_state(session_id, "done")
        return self._result(session_id, thread, "done", snapshot=snap)

    def _result(
        self,
        session_id: str,
        thread: str,
        status: str,
        *,
        snapshot: Any = None,
        retry_after: float | None = None,
    ) -> RunResult:
        cfg: Any = {"configurable": {"thread_id": thread}}
        snap = snapshot or self.graph.app.get_state(cfg)
        values = snap.values or {}
        discards: dict[str, int] = {}
        for reason in values.get("discards") or []:
            discards[reason] = discards.get(reason, 0) + 1
        open_reviews = [
            r[0]
            for r in self.db.query(
                "SELECT review_id FROM review_queue WHERE status = 'open' AND payload LIKE ?",
                (f'%"session_id": {json.dumps(session_id)}%',),
            )
        ]
        return RunResult(
            session_id,
            status,
            dict(values.get("stats") or {}),
            discards,
            open_reviews,
            retry_after or None,
        )


def thread_digest(thread: str) -> str:
    return hashlib.sha256(thread.encode()).hexdigest()[:12]
