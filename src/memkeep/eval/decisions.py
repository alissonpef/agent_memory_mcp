"""Decision-consolidation eval L1/L2/L3 (PRD 6.2, 6.3).

The consolidation graph runs on the synthetic corpus *without* the golden decisions seeded; the
decisions it applies are then matched to the golden ones. A predicted decision matches a golden
one when the repository is the same and either they cite a common evidence message or the cosine
similarity of their statements is >= 0.85 (PRD 6.3; the evidence rule is deterministic and cheap,
the cosine uses the corpus embedder). Supersede precision/recall compares (new -> old) pairs.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from memkeep.consolidate.heuristics import message_signal, select_segments
from memkeep.consolidate.runner import Consolidator
from memkeep.daemon import Services
from memkeep.eval import metrics as M
from memkeep.eval.retrieval import ExperimentResult
from memkeep.llm.gateway import LlmGateway
from memkeep.llm.policy import PolicyBlockedError
from memkeep.llm.providers import FakeChat

log = logging.getLogger(__name__)
COSINE_MATCH = 0.85
_MSG = re.compile(r"\[msg ([^\]]+)\] (\w+): ", re.MULTILINE)


def _norm(text: str) -> str:
    return " ".join(text.split())


_EXISTING = re.compile(r"- id=(\S+) topic=(\S+) since=\S+\n  title: (.*)")


def _oracle_extract(
    msgs: dict[str, str],
    index: dict[str, str],
    by_evidence: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    cands, seen = [], set()
    for alias, text in msgs.items():
        real = index.get(_norm(text)[:100])
        for g in by_evidence.get(real or "", []):
            if g["decision_id"] in seen or not text:
                continue
            seen.add(g["decision_id"])
            quote = " ".join(text.split())[:80].strip()
            cands.append(
                {
                    "topic": g["topic"],
                    "title": g["title"],
                    "statement": g["statement"],
                    "rationale": g.get("rationale"),
                    "evidence_message_ids": [alias],
                    "evidence_quotes": [quote],
                    "confidence": 0.95,
                }
            )
    return {"candidates": cands}


def _oracle_relation(
    user: str,
    by_title: dict[str, dict[str, Any]],
    old_of: dict[str, list[str]],
    by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    title = next((line[7:] for line in user.splitlines() if line.startswith("title: ")), "")
    hit = by_title.get(title)
    existing = _EXISTING.findall(user)
    quote = next((line[3:-1] for line in user.splitlines() if line.startswith('- "')), "x")
    target, relation = None, "unrelated"
    if hit is not None:
        old_titles = {by_id[o]["title"] for o in old_of[hit["decision_id"]] if o in by_id}
        for eid, _topic, etitle in existing:
            if etitle == title:
                target, relation = eid, "duplicates"
                break
            if etitle in old_titles:
                target, relation = eid, "supersedes"
                break
    return {
        "candidate_title": title,
        "existing_decision_id": target,
        "relation": relation,
        "justification_quote": quote[:300],
        "confidence": 0.95,
    }


# ------------------------------------------------------------------ the perfect-model fake
def oracle_chat(golden: Sequence[dict[str, Any]], evidence_text: dict[str, str]) -> FakeChat:
    """A scripted model that behaves like a perfect LLM for the golden decisions."""
    index = {_norm(t)[:100]: mid for mid, t in evidence_text.items()}
    by_evidence: dict[str, list[dict[str, Any]]] = {}
    for g in golden:
        for m in g["evidence_message_ids"]:
            by_evidence.setdefault(m, []).append(g)
    by_title = {g["title"]: g for g in golden}
    old_of = {g["decision_id"]: list(g.get("supersedes") or []) for g in golden}
    by_id = {g["decision_id"]: g for g in golden}

    def messages(user: str) -> dict[str, str]:
        parts = _MSG.split(user)
        return {parts[i]: parts[i + 2].strip() for i in range(1, len(parts) - 2, 3)}

    def respond(schema: Any, _system: str, user: str) -> dict[str, Any]:
        if schema.__name__ == "ExtractionResult":
            return _oracle_extract(messages(user), index, by_evidence)
        if schema.__name__ == "SupersedeCheck":
            return {
                "old_choice": "old",
                "new_choice": "new",
                "same_subject": True,
                "same_choice": False,
            }
        return _oracle_relation(user, by_title, old_of, by_id)

    return FakeChat([respond] * 20000)


# ------------------------------------------------------------------ L3: heuristics only
def heuristic_only(svc: Services, session_ids: Sequence[str]) -> list[dict[str, Any]]:
    """L3: every message that carries a decision signal becomes a candidate."""
    out = []
    for sid in session_ids:
        rows = svc.db.query(
            "SELECT * FROM messages WHERE session_id = ? AND is_active_branch = 1 "
            "AND is_sidechain = 0 AND kind != 'meta' ORDER BY source_offset, source_line",
            (sid,),
        )
        repo_id = svc.db.scalar("SELECT repo_id FROM sessions WHERE session_id = ?", (sid,))
        for seg in select_segments(rows):
            seg_ids = set(seg.message_ids)
            for r in rows:
                if (
                    r["message_id"] in seg_ids
                    and r["role"] in ("user", "assistant")
                    and message_signal(r) == "phrase"
                ):
                    first = re.split(r"(?<=[.!?])\s", (r["text"] or "").strip())[0]
                    out.append(
                        {
                            "repo_id": repo_id,
                            "statement": first[:300],
                            "evidence": {r["message_id"]},
                            "decision_id": None,
                        }
                    )
    return out


# ------------------------------------------------------------------ scoring
@dataclass
class Predicted:
    decision_id: str
    repo_id: str
    statement: str
    evidence: set[str]
    supersedes: set[str]


def load_predicted(svc: Services) -> list[Predicted]:
    ev: dict[str, set[str]] = {}
    for did, mid in svc.db.query("SELECT decision_id, message_id FROM decision_evidence"):
        ev.setdefault(did, set()).add(mid)
    sup: dict[str, set[str]] = {}
    for new, old in svc.db.query(
        "SELECT src_decision_id, dst_decision_id FROM decision_links WHERE relation = 'supersedes'"
    ):
        sup.setdefault(new, set()).add(old)
    return [
        Predicted(
            r["decision_id"],
            r["repo_id"],
            r["statement"],
            ev.get(r["decision_id"], set()),
            sup.get(r["decision_id"], set()),
        )
        for r in svc.db.query("SELECT decision_id, repo_id, statement FROM decisions")
    ]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    num = sum(x * y for x, y in zip(a, b, strict=False))
    da = sum(x * x for x in a) ** 0.5
    db = sum(y * y for y in b) ** 0.5
    return num / (da * db) if da and db else 0.0


def match_predictions(
    pred: Sequence[Predicted],
    golden: Sequence[dict[str, Any]],
    repo_of: dict[str, str],
    embed: Callable[[list[str]], list[list[float]]] | None,
) -> dict[str, str]:
    """predicted decision id -> golden decision id (one-to-one, evidence overlap first)."""
    claimed: set[str] = set()
    out: dict[str, str] = {}
    g_vec: dict[str, list[float]] = {}
    if embed:
        vecs = embed([g["statement"] for g in golden])
        g_vec = {g["decision_id"]: v for g, v in zip(golden, vecs, strict=True)}
    p_vec = dict(
        zip(
            (p.decision_id for p in pred),
            embed([p.statement for p in pred]) if embed and pred else [],
            strict=False,
        )
    )
    for p in sorted(pred, key=lambda x: x.decision_id):
        cands = [
            g
            for g in golden
            if repo_of.get(g["repo"]) == p.repo_id and g["decision_id"] not in claimed
        ]
        best = next((g for g in cands if p.evidence & set(g["evidence_message_ids"])), None)
        if best is None and embed:
            scored = [(_cosine(p_vec[p.decision_id], g_vec[g["decision_id"]]), g) for g in cands]
            scored = [x for x in scored if x[0] >= COSINE_MATCH]
            best = max(scored, key=lambda x: x[0])[1] if scored else None
        if best is not None:
            claimed.add(best["decision_id"])
            out[p.decision_id] = best["decision_id"]
    return out


def score(
    pred: Sequence[Predicted],
    golden: Sequence[dict[str, Any]],
    repo_of: dict[str, str],
    embed: Callable[[list[str]], list[list[float]]] | None,
    scope_golden: Sequence[dict[str, Any]] | None = None,
) -> dict[str, float]:
    gold = list(scope_golden if scope_golden is not None else golden)
    mapping = match_predictions(pred, gold, repo_of, embed)
    tp = len(mapping)
    p, r, f = M.prf(tp, len(pred) - tp, len(gold) - tp)
    pairs_pred = {
        (mapping[n], mapping[o])
        for x in pred
        for n in [x.decision_id]
        for o in x.supersedes
        if n in mapping and o in mapping
    }
    n_pred_pairs = sum(len(x.supersedes) for x in pred)
    gold_pairs = {
        (g["decision_id"], o)
        for g in gold
        for o in g.get("supersedes") or []
        if o in {x["decision_id"] for x in gold}
    }
    tp_pairs = len(pairs_pred & gold_pairs)
    sp = tp_pairs / n_pred_pairs if n_pred_pairs else 0.0
    sr = tp_pairs / len(gold_pairs) if gold_pairs else 0.0
    return {
        "extract_precision": round(p, 4),
        "extract_recall": round(r, 4),
        "extract_f1": round(f, 4),
        "supersede_precision": round(sp, 4),
        "supersede_recall": round(sr, 4),
        "predicted": float(len(pred)),
        "golden": float(len(gold)),
    }


def invariant_violations(svc: Services) -> list[str]:
    """Properties that must hold whatever the model said (PRD 5.12 and the schema)."""
    out: list[str] = []
    for r in svc.db.query(
        "SELECT decision_id FROM decisions WHERE status = 'superseded' "
        "AND (superseded_by IS NULL OR valid_to IS NULL)"
    ):
        out.append(f"superseded_without_successor:{r[0]}")
    links = svc.db.query(
        "SELECT src_decision_id, dst_decision_id FROM decision_links WHERE relation = 'supersedes'"
    )
    graph: dict[str, set[str]] = {}
    for a, b in links:
        graph.setdefault(a, set()).add(b)

    def reaches(start: str, target: str, seen: set[str]) -> bool:
        for nxt in graph.get(start, ()):
            if nxt == target:
                return True
            if nxt not in seen and reaches(nxt, target, seen | {nxt}):
                return True
        return False

    out += [f"cycle:{n}" for n in graph if reaches(n, n, {n})]
    for r in svc.db.query(
        """SELECT d.decision_id FROM decisions d WHERE NOT EXISTS
           (SELECT 1 FROM decision_evidence e WHERE e.decision_id = d.decision_id)"""
    ):
        out.append(f"no_evidence:{r[0]}")
    return out


@dataclass(frozen=True)
class DecisionsEvalConfig:
    """Parameters for scoring consolidation over a fixed session list."""

    golden: Sequence[dict[str, Any]]
    sessions: Sequence[str]
    embed: Callable[[list[str]], list[list[float]]] | None = None
    params: dict[str, Any] | None = None
    progress: Callable[[int, int], None] | None = None


def _run_consolidation_loop(
    svc: Services,
    gateway: LlmGateway,
    sessions: Sequence[str],
    progress: Callable[[int, int], None] | None,
) -> tuple[Counter[str], Counter[str], Counter[str]]:
    cons = Consolidator(svc, gateway)
    stats: Counter[str] = Counter()
    discards: Counter[str] = Counter()
    status: Counter[str] = Counter()
    try:
        for i, sid in enumerate(sessions, start=1):
            try:
                rr = cons.run(sid)
            except PolicyBlockedError:
                status["blocked_policy"] += 1
                continue
            status[rr.status] += 1
            stats.update(rr.stats)
            discards.update(rr.discards)
            if progress:
                progress(i, len(sessions))
    finally:
        cons.close()
    return stats, discards, status


def run_decisions(
    name: str,
    description: str,
    svc: Services,
    gateway: LlmGateway,
    config: DecisionsEvalConfig,
) -> ExperimentResult:
    """Consolidate ``config.sessions`` with ``gateway`` and score against ``config.golden``."""
    golden = config.golden
    res = ExperimentResult(name, description, params=dict(config.params or {}))
    stats, discards, status = _run_consolidation_loop(
        svc, gateway, config.sessions, config.progress
    )
    repo_of = {r["name"]: r["repo_id"] for r in svc.db.query("SELECT repo_id, name FROM repos")}
    ev_scope = {
        r[0]
        for sid in config.sessions
        for r in svc.db.query("SELECT message_id FROM messages WHERE session_id = ?", (sid,))
    }
    scope_gold = [g for g in golden if set(g["evidence_message_ids"]) & ev_scope]
    res.metrics.update(
        score(load_predicted(svc), golden, repo_of, config.embed, scope_golden=scope_gold)
    )
    extracted = stats.get("extracted", 0)
    bad = discards.get("evidence_not_substring", 0) + discards.get("evidence_outside_window", 0)
    res.metrics["evidence_validity"] = round(1 - bad / extracted, 4) if extracted else 1.0
    calls = int(svc.db.scalar("SELECT COUNT(*) FROM llm_calls") or 0)
    res.metrics["llm_calls_per_session"] = (
        round(calls / len(config.sessions), 3) if config.sessions else 0.0
    )
    res.metrics["sessions"] = float(len(config.sessions))
    violations = invariant_violations(svc)
    res.metrics["invariant_violations"] = float(len(violations))
    res.params.update(
        {
            "status": dict(status),
            "discards": dict(discards),
            "stats": dict(stats),
            "violations": violations[:20],
        }
    )
    return res


def golden_sessions(svc: Services, golden: Sequence[dict[str, Any]]) -> list[str]:
    """Main sessions that contain evidence of at least one golden decision."""
    ids = sorted({m for g in golden for m in g["evidence_message_ids"]})
    rows = svc.db.query(
        "SELECT s.session_id, (SELECT MAX(x.ts) FROM messages x WHERE x.session_id = s.session_id "
        "AND x.is_active_branch = 1 AND x.inherited = 0 AND x.is_sidechain = 0) AS last_ts "
        "FROM sessions s WHERE s.parent_session_id IS NULL AND s.is_sidechain = 0 "
        "AND s.tombstoned = 0 AND s.repo_id IS NOT NULL AND EXISTS (SELECT 1 FROM messages m "
        "WHERE m.session_id = s.session_id AND m.message_id IN (SELECT value FROM json_each(?))) "
        "ORDER BY last_ts, s.session_id",
        (json.dumps(ids),),
    )
    return [r[0] for r in rows]
