"""Decision consolidation as a LangGraph (PRD 5.12), the only place LangGraph is used.

Flow (one thread per session and last-message timestamp; checkpoints in ``langgraph.sqlite``)::

    select_segments → extract_candidates (loops per segment) → validate_candidates
      → per candidate: retrieve_similar → judge_relation [→ check_supersede] → validate_judgement
            → apply | human_review (interrupt) | discard → next_candidate

Each model call is its own step, so after a rate limit (or a crash) the run resumes at the call
that failed and never repeats a finished one. ``apply`` is one SQLite transaction and its ids are
deterministic, so a replay is harmless.
"""

from __future__ import annotations

import hashlib
import json
import operator
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from memkeep.consolidate.apply import CycleError, apply_candidate, deterministic_decision_id
from memkeep.consolidate.heuristics import select_segments
from memkeep.consolidate.prompts import (
    CHECK_SYSTEM,
    EXTRACT_SYSTEM,
    JUDGE_SYSTEM,
    ExtractionResult,
    decision_aliases,
    message_aliases,
    render_check_input,
    render_judgement_input,
    render_window,
    resolve_alias,
)
from memkeep.daemon import Services
from memkeep.llm.gateway import LlmGateway
from memkeep.models.decisions import (
    TOPIC_PATTERN,
    RelationJudgement,
    SupersedeCheck,
    quote_in_text,
    slugify_topic,
)
from memkeep.search.lexical import search_decisions
from memkeep.store.db import RowLike
from memkeep.timeutil import to_iso, utcnow

AUTO_MIN = 0.8
REVIEW_MIN = 0.5
AUTO_RELATIONS = {"new", "duplicates", "supersedes", "refines"}
MESSAGE_COLUMNS = "message_id, role, kind, text, tool_calls_json, ts"


class State(TypedDict, total=False):
    session_id: str
    repo_id: str
    branch: str | None
    thread: str
    since: str | None
    segments: list[list[str]]
    seg_idx: int
    raw: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    cand_idx: int
    similar: list[str]
    judgement: dict[str, Any] | None
    route: str
    discards: Annotated[list[str], operator.add]
    stats: dict[str, int]


def _bump(state: State, key: str, n: int = 1) -> dict[str, int]:
    stats = dict(state.get("stats") or {})
    stats[key] = stats.get(key, 0) + n
    return stats


class ConsolidationGraph:
    def __init__(
        self, svc: Services, gateway: LlmGateway, *, checkpoint_path: Path | None = None
    ) -> None:
        self.svc = svc
        self.db = svc.db
        self.gateway = gateway
        path = checkpoint_path or svc.data_dir / "langgraph.sqlite"
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self.saver = SqliteSaver(self._conn)
        self.app = self._build()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------------ helpers
    def _rows(self, ids: Sequence[str]) -> list[RowLike]:
        if not ids:
            return []
        marks = ", ".join("?" for _ in ids)
        rows = self.db.query(
            f"SELECT {MESSAGE_COLUMNS} FROM messages WHERE message_id IN ({marks})", list(ids)
        )
        by_id = {r["message_id"]: r for r in rows}
        return [by_id[i] for i in ids if i in by_id]

    @staticmethod
    def _created_by(gateway: LlmGateway) -> str:
        llm = gateway.settings.llm
        return f"llm:{llm.provider}"

    # ------------------------------------------------------------------ nodes
    def select_segments(self, state: State) -> dict[str, Any]:
        sql = (
            f"SELECT {MESSAGE_COLUMNS} FROM messages WHERE session_id = ? "
            "AND is_active_branch = 1 AND inherited = 0 AND is_sidechain = 0"
        )
        params: list[Any] = [state["session_id"]]
        if state.get("since"):
            sql += " AND ts > ?"
            params.append(state["since"])
        rows = self.db.query(sql + " ORDER BY ts, source_line, message_id", params)
        segments = [s.message_ids for s in select_segments(rows)]
        return {
            "segments": segments,
            "seg_idx": 0,
            "raw": [],
            "stats": {"windows": len(segments), "messages": len(rows)},
        }

    def extract_candidates(self, state: State) -> dict[str, Any]:
        idx = state["seg_idx"]
        ids = state["segments"][idx]
        rows = self._rows(ids)
        result = self.gateway.complete(
            ExtractionResult,
            system=EXTRACT_SYSTEM,
            user=render_window(rows),
            purpose="extract",
            repo_id=state["repo_id"],
        )
        aliases = message_aliases(rows)
        raw = list(state.get("raw") or [])
        for c in result.candidates:
            d = c.model_dump()
            d["evidence_message_ids"] = [resolve_alias(i, aliases) for i in c.evidence_message_ids]
            raw.append({**d, "segment": idx})
        return {"raw": raw, "seg_idx": idx + 1}

    def validate_candidates(self, state: State) -> dict[str, Any]:
        """Anti-hallucination guardrail (no LLM): quotes must be substrings of cited messages,
        cited ids must belong to the window (hence to the active branch)."""
        valid: list[dict[str, Any]] = []
        discards: list[str] = []
        for c in state.get("raw") or []:
            window = set(state["segments"][c["segment"]])
            ids = list(dict.fromkeys(c["evidence_message_ids"]))
            if not ids or any(i not in window for i in ids):
                discards.append("evidence_outside_window")
                continue
            rows = self._rows(ids)
            texts = [r["text"] or "" for r in rows]
            quotes = [q for q in c["evidence_quotes"] if q.strip()]
            if not quotes or not all(any(quote_in_text(q, t) for t in texts) for q in quotes):
                discards.append("evidence_not_substring")
                continue
            topic = slugify_topic(c["topic"])
            if not re.match(TOPIC_PATTERN, topic):
                discards.append("topic_invalid")
                continue
            if not c["statement"].strip() or not c["title"].strip():
                discards.append("empty_text")
                continue
            if float(c["confidence"]) < REVIEW_MIN:
                discards.append("low_confidence")  # not worth a judgement call
                continue
            # one quote per message id for storage; keep each quote with the message that has it
            pairs: list[tuple[str, str]] = []
            for q in quotes:
                owner = next(
                    (r["message_id"] for r in rows if quote_in_text(q, r["text"] or "")), ids[0]
                )
                pairs.append((owner, q[:300]))
            branch = None
            if c.get("branch_scoped"):
                branch = self.db.scalar(
                    "SELECT git_branch FROM sessions WHERE session_id = ?", (state["session_id"],)
                )
            valid.append(
                {
                    **c,
                    "topic": topic,
                    "evidence_ids": [m for m, _ in pairs],
                    "evidence_quotes": [q for _, q in pairs],
                    "evidence_texts_from": ids,
                    "ts": max(r["ts"] for r in rows),
                    "branch": branch,
                }
            )
        valid.sort(key=lambda c: (c["ts"], c["segment"]))
        stats = dict(state.get("stats") or {})
        stats.update(extracted=len(state.get("raw") or []), valid=len(valid))
        return {
            "candidates": valid,
            "cand_idx": 0,
            "discards": discards,
            "stats": stats,
        }

    def retrieve_similar(self, state: State) -> dict[str, Any]:
        cand = state["candidates"][state["cand_idx"]]
        query = f"{cand['title']} {cand['statement']}"[:300]
        ids = [
            d
            for d, _ in search_decisions(
                self.db,
                query,
                repo_id=state["repo_id"],
                statuses=("active",),
                branch=cand.get("branch"),
                limit=5,
            )
        ]
        for r in self.svc.decisions.list_for_repo(
            state["repo_id"], topic=cand["topic"], branch=cand.get("branch"), limit=5
        ):
            if r["decision_id"] not in ids:
                ids.append(r["decision_id"])
        # a decision dated after the candidate can neither be replaced nor repeated by it; equal
        # dates stay (overlapping windows re-extract the same message: that is a duplicate)
        earlier = []
        for did in ids:
            row = self.svc.decisions.get(did)
            if row is not None and row["valid_from"] <= cand["ts"]:
                earlier.append(did)
        return {"similar": earlier[:8], "judgement": None}

    def judge_relation(self, state: State) -> dict[str, Any]:
        cand = state["candidates"][state["cand_idx"]]
        existing = [self.svc.decisions.get(i) for i in state["similar"]]
        rows = [r for r in existing if r is not None]
        judgement = self.gateway.complete(
            RelationJudgement,
            system=JUDGE_SYSTEM,
            user=render_judgement_input(cand, rows),
            purpose="judge",
            repo_id=state["repo_id"],
        )
        out = judgement.model_dump()
        if out["existing_decision_id"]:
            out["existing_decision_id"] = resolve_alias(
                out["existing_decision_id"], decision_aliases(rows)
            )
        return {"judgement": out}

    def check_supersede(self, state: State) -> dict[str, Any]:
        """Narrow second question for every ``supersedes`` claim. A separate node, so a rate
        limit here resumes at this call and never repeats the finished ``judge_relation``."""
        cand = state["candidates"][state["cand_idx"]]
        out = dict(state.get("judgement") or {})
        old = self.svc.decisions.get(out["existing_decision_id"])
        if old is None or out["existing_decision_id"] not in state["similar"]:
            return {}
        check = self.gateway.complete(
            SupersedeCheck,
            system=CHECK_SYSTEM,
            user=render_check_input(cand, old),
            purpose="judge",
            repo_id=state["repo_id"],
        )
        if not check.same_subject:
            out["relation"], out["existing_decision_id"] = "unrelated", None
            return {"judgement": out, "stats": _bump(state, "supersede_other_subject")}
        if check.same_choice:
            out["relation"] = "duplicates"
            return {"judgement": out, "stats": _bump(state, "supersede_same_choice")}
        return {}

    def validate_judgement(self, state: State) -> dict[str, Any]:
        cand = state["candidates"][state["cand_idx"]]
        j = state.get("judgement")
        discards: list[str] = []
        confidence = float(cand["confidence"])
        relation = "new"
        existing_id: str | None = None
        if j is not None:
            confidence = min(confidence, float(j["confidence"]))
            relation = j["relation"]
            existing_id = j["existing_decision_id"]
            texts = [r["text"] or "" for r in self._rows(cand["evidence_texts_from"])]
            if relation == "unrelated" or existing_id is None:
                relation, existing_id = "new", None
            elif existing_id not in state["similar"]:
                discards.append("existing_not_in_candidates")
            elif not quote_in_text(j["justification_quote"], " ".join(texts)):
                discards.append("justification_not_substring")
            else:
                row = self.svc.decisions.get(existing_id)
                if row is None or row["status"] != "active":
                    discards.append("existing_not_active")
                elif relation == "supersedes" and not row["valid_from"] < cand["ts"]:
                    discards.append("supersede_not_later")
        route = self._route(confidence, relation, bool(discards))
        out: dict[str, Any] = {
            "route": route,
            "judgement": {
                "relation": relation,
                "existing_id": existing_id,
                "confidence": confidence,
            },
        }
        if discards:
            out["discards"] = discards
        if route == "discard" and not discards:
            out["discards"] = ["low_confidence"]
        return out

    @staticmethod
    def _route(confidence: float, relation: str, invalid: bool) -> str:
        if invalid or confidence < REVIEW_MIN:
            return "discard"
        if relation == "conflicts" or confidence < AUTO_MIN:
            return "review"
        return "apply" if relation in AUTO_RELATIONS else "discard"

    def _apply(self, state: State, *, edits: dict[str, Any] | None = None) -> str:
        cand = dict(state["candidates"][state["cand_idx"]])
        j = state["judgement"] or {"relation": "new", "existing_id": None, "confidence": 1.0}
        for k in ("title", "statement", "topic"):
            if edits and edits.get(k):
                cand[k] = edits[k]
        did = deterministic_decision_id(state["thread"], state["cand_idx"])
        with self.db.tx():
            return apply_candidate(
                self.db,
                self.svc.decisions,
                self.svc.redactor,
                decision_id=did,
                repo_id=state["repo_id"],
                cand=cand,
                relation=j["relation"],
                existing_id=j["existing_id"],
                confidence=float(j["confidence"]),
                created_by=self._created_by(self.gateway),
            )

    def apply(self, state: State) -> dict[str, Any]:
        try:
            outcome = self._apply(state)
        except CycleError:
            return {"discards": ["cycle"], "stats": _bump(state, "cycle_rejected")}
        return {"stats": _bump(state, outcome)}

    def human_review(self, state: State) -> dict[str, Any]:
        cand = state["candidates"][state["cand_idx"]]
        j = state["judgement"] or {}
        review_id = (
            "R-"
            + hashlib.sha256(f"{state['thread']}:{state['cand_idx']}".encode())
            .hexdigest()[:20]
            .upper()
        )
        kind = {"supersedes": "supersede", "conflicts": "conflict"}.get(
            str(j.get("relation")), "new_decision"
        )
        red = self.svc.redactor.redact
        payload = {
            "thread": state["thread"],
            "session_id": state["session_id"],
            "cand_idx": state["cand_idx"],
            "candidate": {
                "topic": cand["topic"],
                "title": str(red(cand["title"]).text),
                "statement": str(red(cand["statement"]).text),
                "quotes": [str(red(q).text) for q in cand["evidence_quotes"]],
            },
            "judgement": j,
        }
        self.db.execute(
            "INSERT OR IGNORE INTO review_queue(review_id, kind, payload, status, created_at) "
            "VALUES (?,?,?, 'open', ?)",
            (review_id, kind, json.dumps(payload, ensure_ascii=False), to_iso(utcnow())),
        )
        answer = interrupt({"review_id": review_id})
        action = str(answer.get("action"))
        edits = answer.get("edits") if isinstance(answer.get("edits"), dict) else None
        status = {"accept": "accepted", "edit": "edited", "reject": "rejected"}.get(action)
        if status is None:
            raise ValueError("invalid review action")
        self.db.execute(
            "UPDATE review_queue SET status = ?, resolved_at = ? WHERE review_id = ?",
            (status, to_iso(utcnow()), review_id),
        )
        if status == "rejected":
            return {"discards": ["rejected_by_reviewer"], "stats": _bump(state, "rejected")}
        try:
            outcome = self._apply(state, edits=edits if status == "edited" else None)
        except CycleError:
            return {"discards": ["cycle"], "stats": _bump(state, "cycle_rejected")}
        return {"stats": _bump(_with(state, "reviewed"), outcome)}

    def next_candidate(self, state: State) -> dict[str, Any]:
        return {"cand_idx": state["cand_idx"] + 1}

    # ------------------------------------------------------------------ routing
    @staticmethod
    def _after_select(state: State) -> str:
        return "extract_candidates" if state.get("segments") else END

    @staticmethod
    def _after_extract(state: State) -> str:
        return (
            "extract_candidates"
            if state["seg_idx"] < len(state["segments"])
            else "validate_candidates"
        )

    @staticmethod
    def _after_validate(state: State) -> str:
        return "retrieve_similar" if state.get("candidates") else END

    @staticmethod
    def _after_retrieve(state: State) -> str:
        return "judge_relation" if state.get("similar") else "validate_judgement"

    @staticmethod
    def _after_judge(state: State) -> str:
        j = state.get("judgement") or {}
        verify = j.get("relation") == "supersedes" and j.get("existing_decision_id")
        return "check_supersede" if verify else "validate_judgement"

    @staticmethod
    def _after_validate_judgement(
        state: State,
    ) -> str:
        return {"apply": "apply", "review": "human_review"}.get(state["route"], "next_candidate")

    @staticmethod
    def _after_next(state: State) -> str:
        return "retrieve_similar" if state["cand_idx"] < len(state["candidates"]) else END

    def _build(self) -> CompiledStateGraph[State, Any, State, State]:
        g = StateGraph(State)
        for name in (
            "select_segments",
            "extract_candidates",
            "validate_candidates",
            "retrieve_similar",
            "judge_relation",
            "check_supersede",
            "validate_judgement",
            "apply",
            "human_review",
            "next_candidate",
        ):
            g.add_node(name, getattr(self, name))
        g.add_edge(START, "select_segments")
        g.add_conditional_edges(
            "select_segments",
            self._after_select,
            {"extract_candidates": "extract_candidates", END: END},
        )
        g.add_conditional_edges(
            "extract_candidates",
            self._after_extract,
            {
                "extract_candidates": "extract_candidates",
                "validate_candidates": "validate_candidates",
            },
        )
        g.add_conditional_edges(
            "validate_candidates",
            self._after_validate,
            {"retrieve_similar": "retrieve_similar", END: END},
        )
        g.add_conditional_edges(
            "retrieve_similar",
            self._after_retrieve,
            {"judge_relation": "judge_relation", "validate_judgement": "validate_judgement"},
        )
        g.add_conditional_edges(
            "judge_relation",
            self._after_judge,
            {"check_supersede": "check_supersede", "validate_judgement": "validate_judgement"},
        )
        g.add_edge("check_supersede", "validate_judgement")
        g.add_conditional_edges(
            "validate_judgement",
            self._after_validate_judgement,
            {"apply": "apply", "human_review": "human_review", "next_candidate": "next_candidate"},
        )
        g.add_edge("apply", "next_candidate")
        g.add_edge("human_review", "next_candidate")
        g.add_conditional_edges(
            "next_candidate",
            self._after_next,
            {"retrieve_similar": "retrieve_similar", END: END},
        )
        return g.compile(checkpointer=self.saver)


def _with(state: State, key: str) -> State:
    return {**state, "stats": _bump(state, key)}
