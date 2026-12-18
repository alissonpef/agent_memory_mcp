"""Write operations delegated from ``LocalBackend``: remembering notes and forgetting history."""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Sequence
from typing import Any

from memkeep.models.canonical import Agent, make_message_id, make_session_id
from memkeep.models.decisions import TOPIC_PATTERN, slugify_topic
from memkeep.models.decisions_api import (
    DecisionHistoryInput,
    DecisionHistoryOutput,
    DecisionSummary,
    EvidenceRef,
    HistoryItem,
    ListDecisionsInput,
    ListDecisionsOutput,
    ListReviewsOutput,
    ReviewItem,
)
from memkeep.models.tools import MemkeepToolError, RememberInput, RememberOutput
from memkeep.search.service import resolve_branch, resolve_repo
from memkeep.services import Services
from memkeep.store.vectors import CHUNKS_PREFIX, DECISIONS_PREFIX, collection_name
from memkeep.timeutil import parse_ts, to_iso, utcnow

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
MAX_TITLE_CHARS = 120
MAX_EVIDENCE_EXCERPT_CHARS = 300


def new_id(prefix: str) -> str:
    """ULID-style id: 48-bit milliseconds + 80 random bits, Crockford base32 (sortable)."""
    value = (int(time.time() * 1000) << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return f"{prefix}-{''.join(reversed(chars))}"


def decision_summary(svc: Services, row: Any, *, evidence: bool = False) -> DecisionSummary:
    store = svc.decisions
    links = svc.db.query(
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


def list_decisions_op(
    svc: Services,
    fallback_cwd: str | None,
    req: ListDecisionsInput,
    *,
    degraded: bool,
) -> ListDecisionsOutput:
    store = svc.store
    repo = resolve_repo(store, req.repo, req.cwd, fallback_cwd)
    branch, _ = resolve_branch(req.branch, req.cwd or fallback_cwd)
    statuses = (
        ("active", "superseded", "retracted", "pending_review")
        if req.status == "all"
        else (req.status,)
    )
    topic = slugify_topic(req.topic) if req.topic else None
    rows = svc.decisions.list_for_repo(
        repo.repo_id, statuses=statuses, branch=branch, topic=topic, limit=req.limit
    )
    return ListDecisionsOutput(
        repo_id=repo.repo_id,
        decisions=[decision_summary(svc, r) for r in rows],
        degraded=degraded,
    )


def _lineage(svc: Services, decision_id: str) -> list[str]:
    db = svc.db
    seen: set[str] = set()
    stack = [decision_id]
    while stack:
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
    while cur_id:
        row = svc.decisions.get(cur_id)
        nxt = row["superseded_by"] if row is not None else None
        if nxt is None or nxt in seen:
            break
        seen.add(nxt)
        cur_id = nxt
    return list(seen)


def _node(decision_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", decision_id)


def _label(text: str) -> str:
    return text.replace('"', "'").replace("\n", " ")[:60]


def _mermaid(chain: list[HistoryItem], links: list[Any]) -> str:
    lines = ["flowchart LR"]
    for item in chain:
        d = item.decision
        lines.append(f'  {_node(d.decision_id)}["{_label(d.title)} ({d.status})"]')
    for link in links:
        src, dst, rel = _node(link["src"]), _node(link["dst"]), link["relation"]
        arrow = "-->" if rel == "supersedes" else f"-.->|{rel}|"
        lines.append(f"  {dst} {arrow} {src}")
    return "\n".join(lines)


def decision_history_op(
    svc: Services, fallback_cwd: str | None, req: DecisionHistoryInput
) -> DecisionHistoryOutput:
    db = svc.db
    if req.decision_id:
        start = svc.decisions.get(req.decision_id)
        if start is None:
            raise MemkeepToolError("DECISION_NOT_FOUND", f"decision not found: {req.decision_id}")
        repo_id, topic = start["repo_id"], start["topic"]
        rows: Sequence[Any] = [svc.decisions.get(i) for i in _lineage(svc, start["decision_id"])]
    else:
        repo = resolve_repo(svc.store, req.repo, req.cwd, fallback_cwd)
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
    chain_json = json.dumps(in_chain)
    links = db.query(
        "SELECT src_decision_id AS src, dst_decision_id AS dst, relation FROM decision_links "
        "WHERE src_decision_id IN (SELECT value FROM json_each(?)) "
        "AND dst_decision_id IN (SELECT value FROM json_each(?))",
        (chain_json, chain_json),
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
        summary = decision_summary(svc, r, evidence=True)
        chain.append(HistoryItem(decision=summary, relation=relation, at=summary.valid_from))
    return DecisionHistoryOutput(
        repo_id=repo_id, topic=topic, chain=chain, mermaid=_mermaid(chain, links)
    )


def list_reviews_op(svc: Services, status: str = "open") -> ListReviewsOutput:
    items = []
    for r in svc.db.query(
        "SELECT * FROM review_queue WHERE (? = 'all' OR status = ?) ORDER BY created_at, review_id",
        (status, status),
    ):
        p = json.loads(r["payload"])
        cand, j = p.get("candidate", {}), p.get("judgement") or {}
        existing = svc.decisions.get(j["existing_id"]) if j.get("existing_id") else None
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


def _validate_remember(
    svc: Services, fallback_cwd: str | None, inp: RememberInput
) -> tuple[Any, str | None, str | None]:
    repo = resolve_repo(svc.store, inp.repo, inp.cwd, fallback_cwd)
    branch = None
    if inp.branch:
        branch, _ = resolve_branch(inp.branch, inp.cwd or fallback_cwd)
    if inp.kind == "decision" and not inp.topic:
        raise MemkeepToolError("INVALID_ARGUMENT", "topic is required when kind is decision")
    topic = slugify_topic(inp.topic) if inp.topic else None
    if topic is not None and not re.match(TOPIC_PATTERN, topic):
        raise MemkeepToolError("INVALID_ARGUMENT", "invalid topic")
    return repo, branch, topic


def _validate_supersedes(svc: Services, repo_id: str, supersedes: list[str]) -> None:
    for old in supersedes:
        row = svc.decisions.get(old)
        if row is None or row["repo_id"] != repo_id:
            raise MemkeepToolError("DECISION_NOT_FOUND", f"decision not found in this repo: {old}")
        if row["status"] != "active":
            raise MemkeepToolError("INVALID_ARGUMENT", f"decision {old} is not active")


def _insert_manual_decision(
    svc: Services,
    inp: RememberInput,
    context: dict[str, Any],
) -> tuple[str, list[str]]:
    topic = context["topic"]
    if topic is None:
        raise MemkeepToolError("INVALID_ARGUMENT", "topic is required for a decision")
    did = context["decision_id"] or new_id("D")
    red_text = context["red_text"]
    title_red = context["title_red"]
    ts = context["ts"]
    title = (str(title_red) if title_red else str(red_text).splitlines()[0])[:MAX_TITLE_CHARS]
    svc.decisions.insert(
        {
            "decision_id": did,
            "repo_id": context["repo_id"],
            "branch": context["branch"],
            "topic": topic,
            "title": title,
            "statement": str(red_text),
            "rationale": None,
            "alternatives": [],
            "status": "active",
            "valid_from": ts,
            "confidence": 1.0,
            "created_by": "manual",
        },
        [(context["message_id"], str(red_text)[:MAX_EVIDENCE_EXCERPT_CHARS])],
    )
    superseded: list[str] = []
    for old in inp.supersedes:
        svc.decisions.supersede(old, did, ts, created_by="manual")
        superseded.append(old)
    return did, superseded


def remember_note(
    svc: Services,
    fallback_cwd: str | None,
    inp: RememberInput,
    *,
    decision_id: str | None = None,
    at: str | None = None,
) -> RememberOutput:
    """Persist a manual note or decision inside a single transaction and rechunk the session."""
    store = svc.store
    repo, branch, topic = _validate_remember(svc, fallback_cwd, inp)
    red = svc.redactor.redact(inp.text)
    title_red = svc.redactor.redact(inp.title).text if inp.title else None
    ts = at or to_iso(utcnow())
    session_id = make_session_id(Agent.MANUAL, repo.repo_id)
    native = new_id("N")
    message_id = make_message_id(Agent.MANUAL, repo.repo_id, native)
    superseded: list[str] = []
    with store.db.tx():
        _validate_supersedes(svc, repo.repo_id, inp.supersedes)
        store.upsert_session(
            {
                "session_id": session_id,
                "native_session_id": repo.repo_id,
                "agent": Agent.MANUAL.value,
                "title": f"Manual notes — {repo.name}",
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
        result_id, status = message_id, "stored"
        if inp.kind == "decision":
            result_id, superseded = _insert_manual_decision(
                svc,
                inp,
                {
                    "decision_id": decision_id,
                    "topic": topic,
                    "red_text": red.text,
                    "title_red": title_red,
                    "ts": ts,
                    "repo_id": repo.repo_id,
                    "branch": branch,
                    "message_id": message_id,
                },
            )
            status = "active"
        svc.pipeline.rechunk(session_id)
    return RememberOutput(id=result_id, status=status, superseded=superseded, redactions=red.count)


def _resolve_forget_targets(
    svc: Services, *, session_id: str | None, repo: str | None
) -> tuple[list[str], list[tuple[str, str]], str | None]:
    store = svc.store
    if session_id:
        if store.get_session(session_id) is None:
            raise MemkeepToolError("SESSION_NOT_FOUND", f"session not found: {session_id}")
        return [session_id], [("session", session_id)], None
    if repo:
        resolved = resolve_repo(store, repo, None)
        repo_id = resolved.repo_id
        sessions = [
            x[0]
            for x in store.db.query("SELECT session_id FROM sessions WHERE repo_id = ?", (repo_id,))
        ]
        return sessions, [("repo", repo_id)], repo_id
    raise MemkeepToolError("INVALID_ARGUMENT", "pass session_id or repo")


def _delete_session_rows(
    svc: Services, sid: str, drop: dict[str, list[str]], stats: dict[str, int]
) -> None:
    store = svc.store
    crows = store.db.query(
        "SELECT chunk_id, embedded_model FROM chunks WHERE session_id = ?", (sid,)
    )
    for cid, model in crows:
        if model:
            drop.setdefault(collection_name(CHUNKS_PREFIX, model), []).append(cid)
    mids = [
        x[0] for x in store.db.query("SELECT message_id FROM messages WHERE session_id = ?", (sid,))
    ]
    store.db.executemany("DELETE FROM decision_evidence WHERE message_id = ?", [(m,) for m in mids])
    store.db.executemany("DELETE FROM redaction_events WHERE message_id = ?", [(m,) for m in mids])
    stats["messages"] += len(mids)
    stats["chunks"] += len(crows)
    store.db.execute("DELETE FROM chunks WHERE session_id = ?", (sid,))
    store.db.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
    store.db.execute(
        "UPDATE sessions SET parent_session_id = NULL WHERE parent_session_id = ?", (sid,)
    )
    store.db.execute("DELETE FROM sessions WHERE session_id = ?", (sid,))
    stats["sessions"] += 1


def _cleanup_orphan_decisions(
    svc: Services, repo_id: str | None, drop: dict[str, list[str]]
) -> int:
    store = svc.store
    orows = store.db.query(
        "SELECT decision_id, embedded_model FROM decisions d WHERE NOT EXISTS "
        "(SELECT 1 FROM decision_evidence e WHERE e.decision_id = d.decision_id) "
        "OR (? IS NOT NULL AND d.repo_id = ?)",
        (repo_id, repo_id),
    )
    orphan = [x[0] for x in orows]
    for did, model in orows:
        if model:
            drop.setdefault(collection_name(DECISIONS_PREFIX, model), []).append(did)
    store.db.executemany(
        "UPDATE decisions SET superseded_by = NULL, status = 'retracted' WHERE superseded_by = ?",
        [(d,) for d in orphan],
    )
    store.db.executemany("DELETE FROM decisions WHERE decision_id = ?", [(d,) for d in orphan])
    return len(orphan)


def forget_target(
    svc: Services, *, session_id: str | None = None, repo: str | None = None
) -> dict[str, int]:
    """Delete a session or a whole repo, drop its vectors, and record a tombstone."""
    sessions, tomb, repo_id = _resolve_forget_targets(svc, session_id=session_id, repo=repo)
    drop: dict[str, list[str]] = {}
    stats = {"sessions": 0, "messages": 0, "chunks": 0, "decisions": 0}
    with svc.store.db.tx():
        for sid in sessions:
            _delete_session_rows(svc, sid, drop, stats)
        stats["decisions"] = _cleanup_orphan_decisions(svc, repo_id, drop)
        if repo_id:
            svc.store.db.execute("DELETE FROM repo_aliases WHERE repo_id = ?", (repo_id,))
            svc.store.db.execute("DELETE FROM repos WHERE repo_id = ?", (repo_id,))
        for kind, key in tomb:
            svc.store.add_tombstone(kind, key)
    for collection, ids in drop.items():
        svc.vectors.delete(collection, ids)
    return stats
