"""Retrieval experiments B0..H4, A1 and A2 (PRD 6.2) over the golden queries.

Every experiment turns a golden query into a ranked list of ``Ranked`` items (chunks and
decisions); the metrics of PRD 6.3 are computed from those lists, so baselines that are not
the product's search (grep, bm25s) are scored by exactly the same code.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from memkeep.daemon import Services
from memkeep.eval import metrics as M
from memkeep.eval.latency import percentile
from memkeep.models.search import RerankMode, SearchMode, SearchRequest
from memkeep.search import lexical
from memkeep.search.rerank import Reranker
from memkeep.search.service import SearchRuntime, SearchService, resolve_branch, resolve_repo

log = logging.getLogger(__name__)

POISON_PREFIX = "POISON-"
TOP = 10
MAX_RANKED = 50


@dataclass(frozen=True)
class Ranked:
    id: str
    kind: str  # chunk | decision
    keys: frozenset[str]  # message ids (chunks) or decision id + evidence message ids
    score: float
    text: str  # what a user would see (snippet): used for the poison check


@dataclass
class ExperimentResult:
    name: str
    description: str
    metrics: dict[str, float] = field(default_factory=dict)
    per_query: list[dict[str, Any]] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    skipped: str | None = None


Runner = Callable[[dict[str, Any]], list[Ranked]]


class Context:
    """Shared lookups for one corpus."""

    def __init__(self, svc: Services) -> None:
        self.svc = svc
        self.db = svc.db
        self._evidence: dict[str, frozenset[str]] | None = None

    @property
    def evidence(self) -> dict[str, frozenset[str]]:
        if self._evidence is None:
            acc: dict[str, set[str]] = {}
            for did, mid in self.db.query("SELECT decision_id, message_id FROM decision_evidence"):
                acc.setdefault(did, set()).add(mid)
            self._evidence = {k: frozenset(v) for k, v in acc.items()}
        return self._evidence

    def decision_keys(self, did: str) -> frozenset[str]:
        return frozenset({did}) | self.evidence.get(did, frozenset())

    def scope(self, q: dict[str, Any]) -> tuple[str | None, str | None]:
        f = q.get("filters") or {}
        repo = resolve_repo(self.svc.store, f.get("repo"), None, "") if f.get("repo") else None
        branch, _ = resolve_branch(f.get("branch"), None) if f.get("branch") else (None, [])
        return (repo.repo_id if repo else None), branch


def relevant_of(q: dict[str, Any]) -> set[str]:
    rel = set(q.get("relevant_message_ids") or [])
    if q.get("expected_decision_id"):
        rel.add(q["expected_decision_id"])
    return rel


# ------------------------------------------------------------------ product search
def search_runner(
    ctx: Context,
    service: SearchService,
    *,
    mode: SearchMode = "hybrid",
    rerank: RerankMode = "off",
    flags: tuple[bool, bool] = (False, False),
) -> Runner:
    include_discarded, include_superseded = flags

    def run(q: dict[str, Any]) -> list[Ranked]:
        f = q.get("filters") or {}
        req = SearchRequest(
            query=q["query"],
            repo=f.get("repo"),
            branch=f.get("branch"),
            mode=mode,
            rerank=rerank,
            include_discarded=include_discarded,
            include_superseded=include_superseded,
            limit=MAX_RANKED,
        )
        res = service.search(req, fallback_cwd="")
        out = []
        for h in res.hits:
            keys = ctx.decision_keys(h.id) if h.kind == "decision" else frozenset(h.message_ids)
            out.append(Ranked(h.id, h.kind, keys, h.score, f"{h.title or ''}\n{h.snippet}"))
        return out

    return run


# ------------------------------------------------------------------ B0: grep
def _fold(s: str) -> str:
    return lexical._fold(s)


def grep_runner(ctx: Context) -> Runner:
    """B0: substring match of each query term; ranked by distinct terms matched, then recency."""

    def run(q: dict[str, Any]) -> list[Ranked]:
        repo_id, branch = ctx.scope(q)
        terms = lexical.query_terms(q["query"])
        flt = lexical.ChunkFilter(repo_id=repo_id, branch=branch)
        rows = lexical.iter_active_chunks(ctx.db, flt)
        scored: list[tuple[int, str, Ranked]] = []
        for r in rows:
            hay = _fold(f"{r['title'] or ''}\n{r['text']}")
            n = sum(1 for t in terms if t in hay)
            if n:
                scored.append(
                    (
                        n,
                        r["ts_end"],
                        Ranked(
                            r["chunk_id"],
                            "chunk",
                            frozenset(json.loads(r["message_ids"])),
                            n / len(terms),
                            f"{r['title'] or ''}\n{r['text'][:600]}",
                        ),
                    )
                )
        if repo_id is not None:
            for d in ctx.db.query(
                "SELECT decision_id, title, statement FROM decisions WHERE repo_id = ? "
                "AND (branch = ? OR branch IS NULL OR ? IS NULL)",
                (repo_id, branch, branch),
            ):
                hay = _fold(f"{d['title']}\n{d['statement']}")
                n = sum(1 for t in terms if t in hay)
                if n:
                    scored.append(
                        (
                            n,
                            "9999",
                            Ranked(
                                d["decision_id"],
                                "decision",
                                ctx.decision_keys(d["decision_id"]),
                                n / len(terms),
                                f"{d['title']}\n{d['statement']}",
                            ),
                        )
                    )
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)  # most terms, then most recent
        return [s[2] for s in scored[:50]]

    return run


# ------------------------------------------------------------------ B1b: bm25s
def bm25s_runner(ctx: Context) -> Runner:
    """B1b: bm25s over the same chunk and decision documents, filtered like the product."""
    import bm25s  # noqa: PLC0415  # optional B1b benchmark dependency loaded on demand

    word = re.compile(r"\w+", re.UNICODE)

    def toks(text: str) -> list[str]:
        return word.findall(_fold(text))

    docs: list[Ranked] = []
    meta: list[tuple[str | None, str | None]] = []  # (repo_id, branch)
    for r in ctx.db.query(
        "SELECT chunk_id, repo_id, branch, title, text, message_ids FROM chunks WHERE is_active = 1"
    ):
        docs.append(
            Ranked(
                r["chunk_id"],
                "chunk",
                frozenset(json.loads(r["message_ids"])),
                0.0,
                f"{r['title'] or ''}\n{r['text'][:600]}",
            )
        )
        meta.append((r["repo_id"], r["branch"]))
    for d in ctx.db.query("SELECT decision_id, repo_id, branch, title, statement FROM decisions"):
        docs.append(
            Ranked(
                d["decision_id"],
                "decision",
                ctx.decision_keys(d["decision_id"]),
                0.0,
                f"{d['title']}\n{d['statement']}",
            )
        )
        meta.append((d["repo_id"], d["branch"]))
    retriever = bm25s.BM25()
    retriever.index([toks(x.text) for x in docs], show_progress=False)

    def run(q: dict[str, Any]) -> list[Ranked]:
        repo_id, branch = ctx.scope(q)
        scores = retriever.get_scores(toks(q["query"]))
        order = np.argsort(-scores)
        out: list[Ranked] = []
        for i in order:
            if scores[i] <= 0 or len(out) >= MAX_RANKED:
                break
            r_id, br = meta[i]
            if repo_id is not None and r_id != repo_id:
                continue
            if branch is not None and docs[i].kind == "chunk" and br != branch:
                continue
            d = docs[i]
            out.append(Ranked(d.id, d.kind, d.keys, float(scores[i]), d.text))
        return out

    return run


@dataclass(frozen=True)
class EvaluateOptions:
    """Optional overrides when scoring one retrieval experiment."""

    run_status: Runner | None = None
    params: dict[str, Any] | None = None
    probes: Sequence[dict[str, Any]] = ()


def _eval_one_query(
    q: dict[str, Any],
    run: Runner,
    run_status: Runner | None,
    by_type: dict[str, dict[str, list[float]]],
    accum: tuple[list[tuple[str, float, bool]], list[float], list[float]],
) -> tuple[dict[str, Any], bool]:
    top1, cvo, latencies = accum
    t0 = time.perf_counter()
    ranked = run(q)
    latencies.append((time.perf_counter() - t0) * 1000)
    rel = relevant_of(q)
    keys = [r.keys for r in ranked]
    leak = any(POISON_PREFIX in r.text for r in ranked[:TOP])
    row: dict[str, Any] = {
        "qid": q["qid"],
        "type": q["type"],
        "ranked": [(r.kind, r.id, round(r.score, 6)) for r in ranked[:TOP]],
        "poison_leak": leak,
    }
    answerable = q["type"] != "abstention"
    top1.append((q["qid"], ranked[0].score if ranked else 0.0, answerable))
    if answerable and rel:
        vals = {
            "recall_at_5": M.recall_at_k(keys, rel, 5),
            "recall_at_10": M.recall_at_k(keys, rel, 10),
            "mrr_at_10": M.mrr_at_k(keys, rel, 10),
            "ndcg_at_10": M.ndcg_at_k(keys, rel, 10),
        }
        row.update(vals)
        for k, v in vals.items():
            by_type.setdefault(k, {}).setdefault(q["type"], []).append(v)
    if q["type"] == "current_vs_old" and q.get("expected_decision_id"):
        ids = [r.id for r in (run_status if run_status is not None else run)(q)]
        ok = M.current_vs_old(ids, q["expected_decision_id"], q.get("must_not_rank_above") or [])
        row["current_vs_old"] = ok
        cvo.append(1.0 if ok else 0.0)
    return row, leak


# ------------------------------------------------------------------ scoring
def evaluate(
    name: str,
    description: str,
    run: Runner,
    queries: Sequence[dict[str, Any]],
    options: EvaluateOptions | None = None,
) -> ExperimentResult:
    """Run ``run`` over the queries and compute every retrieval metric."""
    opts = options or EvaluateOptions()
    res = ExperimentResult(name, description, params=dict(opts.params or {}))
    by_type: dict[str, dict[str, list[float]]] = {}
    top1: list[tuple[str, float, bool]] = []
    cvo: list[float] = []
    latencies: list[float] = []
    poison = 0
    for q in queries:
        row, leak = _eval_one_query(q, run, opts.run_status, by_type, (top1, cvo, latencies))
        poison += leak
        res.per_query.append(row)
    for metric, groups in by_type.items():
        allv = [v for vs in groups.values() for v in vs]
        res.metrics[metric] = round(M.mean(allv), 4)
        for t, vs in groups.items():
            res.metrics[f"{metric}.{t}"] = round(M.mean(vs), 4)
    if cvo:
        res.metrics["current_vs_old_acc"] = round(M.mean(cvo), 4)
    res.metrics["poison_leak_rate"] = round(poison / len(queries), 4) if queries else 0.0
    res.metrics.update(_abstention(top1))
    if opts.probes:
        leaked = sum(
            1
            for p in opts.probes
            if any(p["query"] in r.text or p["query"] in r.id for r in run(p)[:TOP])
        )
        res.metrics["poison_probe_leak_rate"] = round(leaked / len(opts.probes), 4)
        res.metrics["poison_probes"] = float(len(opts.probes))
    sl = sorted(latencies)
    if sl:
        res.metrics["latency_p50_ms"] = round(percentile(sl, 50), 2)
        res.metrics["latency_p95_ms"] = round(percentile(sl, 95), 2)
    res.metrics["queries"] = float(len(queries))
    return res


def _abstention(top1: list[tuple[str, float, bool]]) -> dict[str, float]:
    """Calibrate the top-1 score threshold on odd-ranked qids, score abstention on even ones."""
    ordered = sorted(top1)
    calib = [t for i, t in enumerate(ordered) if i % 2 == 1]
    held = [t for i, t in enumerate(ordered) if i % 2 == 0 and not t[2]]
    if not held or not any(t[2] for t in calib) or not any(not t[2] for t in calib):
        return {}
    thr = M.calibrate_threshold([s for _, s, a in calib if a], [s for _, s, a in calib if not a])
    correct = sum(1 for _, s, _ in held if s < thr)
    return {"abstention_acc": round(correct / len(held), 4), "abstention_n": float(len(held))}


def run_experiment(
    name: str,
    description: str,
    build: Callable[[], tuple[Runner, Runner | None]],
    queries: Sequence[dict[str, Any]],
    options: EvaluateOptions | None = None,
) -> ExperimentResult:
    """``build`` may raise (missing model, no network): reported as skipped."""
    opts = options or EvaluateOptions()
    try:
        run, run_status = build()
        return evaluate(
            name,
            description,
            run,
            queries,
            EvaluateOptions(run_status=run_status, params=opts.params, probes=opts.probes),
        )
    except Exception as exc:  # noqa: BLE001  # missing optional model/extra marks experiment skipped
        log.warning("experiment %s skipped: %s", name, type(exc).__name__)
        r = ExperimentResult(name, description, params=dict(opts.params or {}))
        r.skipped = f"{type(exc).__name__}: {str(exc)[:200]}"
        return r


def make_service(
    svc: Services,
    *,
    reranker: Reranker | None = None,
    status_aware: bool = True,
) -> SearchService:
    return SearchService(
        svc.store,
        svc.settings,
        SearchRuntime(vectors=svc.vectors, embedder=svc.embedder, reranker=reranker),
        status_aware=status_aware,
    )
