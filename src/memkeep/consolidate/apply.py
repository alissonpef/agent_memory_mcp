"""Writing decisions found by the consolidation graph (PRD 5.12 node ``apply``).

Everything here runs in the caller's transaction. Text from the model is re-redacted before it is
stored, and evidence quotes are the ones validated as substrings of stored messages.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from memkeep.models.decisions import slugify_topic
from memkeep.redact.engine import Redactor
from memkeep.store.db import Database
from memkeep.store.repo import DecisionStore
from memkeep.timeutil import to_iso, utcnow


class CycleError(ValueError):
    """The link would close a loop in the supersede graph."""


def deterministic_decision_id(thread: str, index: int) -> str:
    """Same (thread, candidate index) ⇒ same id, so replaying ``apply`` after a crash between
    the commit and the checkpoint never creates a second decision."""
    digest = hashlib.sha256(f"{thread}:{index}".encode()).hexdigest()[:20].upper()
    return f"D-{digest}"


def would_create_cycle(db: Database, src: str, dst: str) -> bool:
    """``src`` supersedes ``dst``: does ``dst`` already (transitively) supersede ``src``?"""
    if src == dst:
        return True
    seen: set[str] = set()
    stack = [dst]
    while stack:
        cur = stack.pop()
        if cur == src:
            return True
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
    return False


@dataclass(frozen=True)
class LinkSpec:
    """Edge and provenance metadata written into ``decision_links``."""

    src: str
    dst: str
    relation: str
    confidence: float
    created_by: str


@dataclass(frozen=True)
class CandidateWrite:
    """Validated candidate payload plus judgement details for transactional persistence."""

    decision_id: str
    repo_id: str
    cand: dict[str, Any]
    relation: str
    existing_id: str | None
    confidence: float
    created_by: str


def add_link(db: Database, link: LinkSpec) -> None:
    if link.relation == "supersedes" and would_create_cycle(db, link.src, link.dst):
        raise CycleError("supersede cycle")
    db.execute(
        "INSERT OR IGNORE INTO decision_links(src_decision_id, dst_decision_id, relation, "
        "confidence, created_by, created_at) VALUES (?,?,?,?,?,?)",
        (link.src, link.dst, link.relation, link.confidence, link.created_by, to_iso(utcnow())),
    )


def apply_candidate(
    db: Database,
    decisions: DecisionStore,
    redactor: Redactor,
    spec: CandidateWrite,
) -> str:
    """Apply one validated candidate. Returns the outcome:
    ``created`` | ``superseded`` | ``duplicate`` | ``exists``."""
    cand = spec.cand
    evidence = list(zip(cand["evidence_ids"], cand["evidence_quotes"], strict=False))
    if spec.relation == "duplicates" and spec.existing_id:
        db.executemany(
            "INSERT OR IGNORE INTO decision_evidence(decision_id, message_id, quote) "
            "VALUES (?,?,?)",
            [(spec.existing_id, m, q[:300]) for m, q in evidence],
        )
        return "duplicate"
    if decisions.get(spec.decision_id) is not None:
        return "exists"
    red = redactor.redact
    ts = cand["ts"]
    row = {
        "decision_id": spec.decision_id,
        "repo_id": spec.repo_id,
        "branch": cand.get("branch"),
        "topic": slugify_topic(cand["topic"]),
        "title": str(red(cand["title"]).text)[:120],
        "statement": str(red(cand["statement"]).text),
        "rationale": str(red(cand["rationale"]).text) if cand.get("rationale") else None,
        "alternatives": [str(red(a).text) for a in cand.get("alternatives_rejected") or []],
        "status": "active",
        "valid_from": ts,
        "confidence": float(spec.confidence),
        "created_by": spec.created_by,
    }
    # check before writing anything: a refused link must leave no new decision behind
    if (
        spec.relation == "supersedes"
        and spec.existing_id
        and would_create_cycle(db, spec.decision_id, spec.existing_id)
    ):
        raise CycleError("supersede cycle")
    decisions.insert(row, [(m, q[:300]) for m, q in evidence])
    if spec.relation == "supersedes" and spec.existing_id:
        decisions.supersede(
            spec.existing_id,
            spec.decision_id,
            ts,
            created_by=spec.created_by,
            confidence=spec.confidence,
        )
        return "superseded"
    if spec.existing_id and spec.relation in ("refines", "conflicts"):
        add_link(
            db,
            LinkSpec(
                src=spec.decision_id,
                dst=spec.existing_id,
                relation=spec.relation,
                confidence=spec.confidence,
                created_by=spec.created_by,
            ),
        )
    return "created"
