"""``SearchService.search(SearchRequest) -> SearchResponse`` (PRD 5.7.1, 5.9 to 5.11).

Four rankers enter one Reciprocal Rank Fusion: lexical chunks, dense chunks, lexical decisions
and dense decisions (DECISIONS D-019). Superseded decisions are excluded unless asked for, and
then never rank above the decision that replaced them. Ties: decision first, then most recent.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from memkeep.config import Settings
from memkeep.embed.base import Embedder
from memkeep.models.search import (
    ResolvedRepo,
    ScoreComponents,
    SearchHit,
    SearchMode,
    SearchRequest,
    SearchResponse,
)
from memkeep.search import dense, lexical
from memkeep.search.fusion import rrf
from memkeep.search.repo_resolve import CURRENT_BRANCH, repo_for_path, resolve_branch, resolve_repo
from memkeep.search.rerank import BudgetedReranker, Reranker
from memkeep.store.repo import Store
from memkeep.store.vectors import CHUNKS_PREFIX, DECISIONS_PREFIX, VectorStore, collection_name
from memkeep.timeutil import epoch_s, parse_ts, to_iso, utcnow

__all__ = [
    "CURRENT_BRANCH",
    "SearchRuntime",
    "SearchService",
    "make_snippet",
    "repo_for_path",
    "resolve_branch",
    "resolve_repo",
    "search_progress",
]

search_progress: ContextVar[Callable[[int, str], None] | None] = ContextVar(
    "search_progress", default=None
)


def _progress(completed: int, label: str) -> None:
    callback = search_progress.get()
    if callback is not None:
        callback(completed, label)


log = logging.getLogger(__name__)
QUERY_CACHE_SIZE = 256
SNIPPET_MAX = 600
DENSE_COMPLETE_RATIO = 0.95
CHUNK_BATCH_SIZE = 500
PASSAGE_MAX_CHARS = 2000


def make_snippet(text: str, terms: Sequence[str], limit: int = SNIPPET_MAX) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    folded = lexical._fold(text)
    pos = min((p for p in (folded.find(t) for t in terms if t) if p >= 0), default=0)
    start = max(0, pos - limit // 4)
    end = min(len(text), start + limit - 2)
    start = max(0, end - (limit - 2))
    out = text[start:end]
    return ("…" if start > 0 else "") + out + ("…" if end < len(text) else "")


@dataclass
class _Candidate:
    kind: str
    id: str
    score: float
    ranks: dict[str, int]
    ts: float = 0.0


@dataclass(frozen=True)
class SearchRuntime:
    """Optional vector store, embedder, and reranker collaborators for ``SearchService``."""

    vectors: VectorStore | None = None
    embedder: Embedder | None = None
    reranker: Reranker | None = None
    reranker_factory: Callable[[bool], Reranker | None] | None = None


def _passage(row: dict[str, Any], kind: str) -> str:
    if kind == "chunk":
        return f"{row.get('title') or ''}\n{row['text']}"[:PASSAGE_MAX_CHARS]
    return f"{row['title']}\n{row['statement']}"[:PASSAGE_MAX_CHARS]


def _superseded_below(
    cands: list[_Candidate], rows: dict[tuple[str, str], dict[str, Any]]
) -> list[_Candidate]:
    """If A supersedes B and both are listed, B goes right below A (PRD 5.11)."""
    order = list(cands)
    changed = True
    guard = 0
    while changed and guard < len(order) * 2:
        changed = False
        guard += 1
        pos = {(c.kind, c.id): i for i, c in enumerate(order)}
        for i, c in enumerate(order):
            if c.kind != "decision":
                continue
            succ = rows[(c.kind, c.id)].get("superseded_by")
            j = pos.get(("decision", succ)) if succ else None
            if j is not None and j > i:
                item = order.pop(i)
                order.insert(j, item)  # j shifted by the pop: lands right after A
                changed = True
                break
    return order


class SearchService:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        runtime: SearchRuntime | None = None,
        *,
        degraded: bool = False,
        status_aware: bool = True,
    ) -> None:
        # ``status_aware=False`` is the A2 ablation of the eval: decision status is ignored.
        rt = runtime or SearchRuntime()
        self.status_aware = status_aware
        self.store = store
        self.settings = settings
        self.vectors = rt.vectors
        self.embedder = rt.embedder
        self._reranker = BudgetedReranker(rt.reranker) if rt.reranker is not None else None
        self._reranker_factory = None if degraded else rt.reranker_factory
        self._query_vectors: OrderedDict[str, list[float]] = OrderedDict()
        self._reranker_failed: set[bool] = set()
        self.degraded = degraded

    def _effective_mode(self, req: SearchRequest, warnings: list[str]) -> SearchMode:
        dense_ok = self.vectors is not None and self.embedder is not None and not self.degraded
        if req.mode != "lexical" and not dense_ok:
            if not self.degraded:
                warnings.append("dense_unavailable: answering with lexical search only")
            return "lexical"
        return req.mode

    def _collect_chunk_rankings(
        self,
        req: SearchRequest,
        flt: lexical.ChunkFilter,
        flags: tuple[bool, bool],
        qvec: list[float] | None,
    ) -> tuple[dict[str, list[tuple[str, str]]], list[str]]:
        use_lex, use_dense = flags
        cfg = self.settings.search
        rankings: dict[str, list[tuple[str, str]]] = {}
        warnings: list[str] = []
        if use_lex:
            rankings["lex"] = [
                ("chunk", c)
                for c, _ in lexical.search_chunks(self.store.db, req.query, flt, cfg.n_lex)
            ]
        if (
            use_dense
            and qvec is not None
            and self.vectors is not None
            and self.embedder is not None
        ):
            col = collection_name(CHUNKS_PREFIX, self.embedder.model_slug)
            hits = dense.search(self.vectors, col, qvec, dense.chunk_where(flt), cfg.n_dense)
            rankings["dense"] = [("chunk", c) for c, _ in hits]
            warnings += self._dense_coverage(flt)
        return rankings, warnings

    def _collect_decision_rankings(
        self,
        req: SearchRequest,
        flt: lexical.DecisionFilter,
        flags: tuple[bool, bool],
        qvec: list[float] | None,
    ) -> dict[str, list[tuple[str, str]]]:
        use_lex, use_dense = flags
        cfg = self.settings.search
        rankings: dict[str, list[tuple[str, str]]] = {}
        if use_lex:
            lex_d = lexical.search_decisions(
                self.store.db,
                req.query,
                lexical.DecisionFilter(
                    repo_id=flt.repo_id,
                    statuses=flt.statuses,
                    branch=flt.branch,
                    limit=cfg.n_lex,
                ),
            )
            rankings["lex_decision"] = [
                ("decision", d) for d in self._valid_decisions([d for d, _ in lex_d], req)
            ]
        if (
            use_dense
            and qvec is not None
            and self.vectors is not None
            and self.embedder is not None
        ):
            col = collection_name(DECISIONS_PREFIX, self.embedder.model_slug)
            hits = dense.search(
                self.vectors,
                col,
                qvec,
                dense.decision_where(flt.repo_id, flt.statuses, flt.branch),
                cfg.n_dense,
            )
            rankings["dense_decision"] = [
                ("decision", d) for d in self._valid_decisions([d for d, _ in hits], req)
            ]
        return rankings

    def _apply_rerank(
        self,
        req: SearchRequest,
        cands: list[_Candidate],
        rows: dict[tuple[str, str], dict[str, Any]],
        warnings: list[str],
    ) -> tuple[list[_Candidate], bool]:
        if req.rerank == "off" or not cands:
            return cands, False
        rr = self._get_reranker(allow_download=req.rerank == "on")
        m = min(self.settings.search.rerank_top_m, len(cands))
        if rr is None:
            if req.rerank == "on":
                warnings.append("reranker_unavailable")
            return cands, False
        if req.rerank == "auto" and not rr.fits(m, self.settings.search.rerank_budget_ms):
            warnings.append("rerank_skipped_over_budget")
            return cands, False
        return self._rerank(req.query, cands, rows, rr), True

    def search(self, req: SearchRequest, *, fallback_cwd: str | None = None) -> SearchResponse:
        cfg = self.settings.search
        repo = None if req.all_repos else resolve_repo(self.store, req.repo, req.cwd, fallback_cwd)
        repo_id = repo.repo_id if repo is not None else None
        branch, warnings = resolve_branch(req.branch, req.cwd or fallback_cwd)
        mode = self._effective_mode(req, warnings)
        flags = (mode in ("hybrid", "lexical"), mode in ("hybrid", "semantic"))
        flt = lexical.ChunkFilter(
            repo_id=repo_id,
            branch=branch,
            agents=list(req.agents),
            since=to_iso(req.since) if req.since else None,
            until=to_iso(req.until) if req.until else None,
            include_discarded=req.include_discarded,
            include_sidechains=req.include_sidechains,
        )
        with_old = req.include_superseded or not self.status_aware
        statuses = ["active", "superseded"] if with_old else ["active"]
        _progress(1, "Preparation complete. Searching conversations and decisions.")
        qvec = self._embed_query(req.query) if flags[1] and self.embedder is not None else None
        rankings: dict[str, list[tuple[str, str]]] = {}
        if "chunk" in req.kinds:
            chunk_ranks, cov_warnings = self._collect_chunk_rankings(req, flt, flags, qvec)
            rankings.update(chunk_ranks)
            warnings.extend(cov_warnings)
        if "decision" in req.kinds:
            dflt = lexical.DecisionFilter(repo_id=repo_id, statuses=statuses, branch=branch)
            rankings.update(self._collect_decision_rankings(req, dflt, flags, qvec))
        _progress(2, "Matches located. Ranking results.")
        weights = {
            "lex": cfg.w_lex,
            "lex_decision": cfg.w_lex,
            "dense": cfg.w_dense,
            "dense_decision": cfg.w_dense,
        }
        cands, rows = self._fuse_and_load(rrf(rankings, weights, cfg.rrf_k), with_old=with_old)
        cands, reranked = self._apply_rerank(req, cands, rows, warnings)
        if reranked and with_old and self.status_aware:
            cands = _superseded_below(cands, rows)
        _progress(3, "Ranking complete. Preparing excerpts.")
        terms = lexical.query_terms(req.query)
        hits_out = [
            self._hit(i + 1, c, rows[(c.kind, c.id)], terms)
            for i, c in enumerate(cands[: req.limit])
        ]
        return SearchResponse(
            query=req.query,
            resolved_repo=(
                ResolvedRepo(repo_id=repo.repo_id, name=repo.name, branch_filter=branch)
                if repo is not None
                else None
            ),
            mode_used=mode,
            reranked=reranked,
            degraded=self.degraded,
            index_lag_seconds=self._lag(),
            hits=hits_out,
            warnings=warnings,
        )

    def _fuse_and_load(
        self, fused: Mapping[Any, Any], *, with_old: bool
    ) -> tuple[list[_Candidate], dict[tuple[str, str], dict[str, Any]]]:
        cands = [
            _Candidate(kind=str(k[0]), id=str(k[1]), score=f.score, ranks=f.ranks)
            for k, f in fused.items()
        ]
        rows = self._load(cands)
        cands = [c for c in cands if (c.kind, c.id) in rows]
        for c in cands:
            c.ts = rows[(c.kind, c.id)]["_ts"]
        cands.sort(
            key=lambda c: (-round(c.score, 12), 0 if c.kind == "decision" else 1, -c.ts, c.id)
        )
        if with_old and self.status_aware:
            cands = _superseded_below(cands, rows)
        return cands, rows

    # ------------------------------------------------------------------ helpers
    def _valid_decisions(self, ids: list[str], req: SearchRequest) -> list[str]:
        if not ids or not (req.since or req.until):
            return ids
        rows = {
            r["decision_id"]: r
            for r in self.store.db.query(
                "SELECT decision_id, valid_from, valid_to FROM decisions "
                "WHERE decision_id IN (SELECT value FROM json_each(?))",
                (json.dumps(ids),),
            )
        }
        out: list[str] = []
        for did in ids:
            row = rows.get(did)
            if row is None:
                continue
            vf, vt = parse_ts(row["valid_from"]), parse_ts(row["valid_to"])
            if (req.until and vf and vf > req.until) or (req.since and vt and vt < req.since):
                continue
            out.append(did)
        return out

    def _dense_coverage(self, flt: lexical.ChunkFilter) -> list[str]:
        total, done = lexical.count_active_chunks(self.store.db, flt)
        if total and done / total < DENSE_COMPLETE_RATIO:
            return ["dense_index_incomplete"]
        return []

    def _load(self, cands: list[_Candidate]) -> dict[tuple[str, str], dict[str, Any]]:
        out: dict[tuple[str, str], dict[str, Any]] = {}
        chunk_ids = [c.id for c in cands if c.kind == "chunk"]
        for i in range(0, len(chunk_ids), CHUNK_BATCH_SIZE):
            part = chunk_ids[i : i + CHUNK_BATCH_SIZE]
            for r in self.store.db.query(
                """SELECT c.*, s.branch_source FROM chunks c
                    JOIN sessions s ON s.session_id = c.session_id
                    WHERE c.chunk_id IN (SELECT value FROM json_each(?))
                    AND s.tombstoned = 0""",
                (json.dumps(part),),
            ):
                d = dict(r)
                ts = parse_ts(d["ts_end"])
                d["_ts"] = epoch_s(ts) if ts else 0
                out[("chunk", d["chunk_id"])] = d
        decision_ids = [c.id for c in cands if c.kind == "decision"]
        if decision_ids:
            self._load_decisions(decision_ids, out)
        return out

    def _load_decisions(
        self, decision_ids: list[str], out: dict[tuple[str, str], dict[str, Any]]
    ) -> None:
        ev_by_id: dict[str, list[dict[str, Any]]] = {did: [] for did in decision_ids}
        for e in self.store.db.query(
            """SELECT e.decision_id, e.message_id, m.session_id, m.agent
               FROM decision_evidence e
               JOIN messages m ON m.message_id = e.message_id
               WHERE e.decision_id IN (SELECT value FROM json_each(?))
               ORDER BY m.ts""",
            (json.dumps(decision_ids),),
        ):
            ev_by_id.setdefault(e["decision_id"], []).append(dict(e))
        for r in self.store.db.query(
            "SELECT * FROM decisions WHERE decision_id IN (SELECT value FROM json_each(?))",
            (json.dumps(decision_ids),),
        ):
            d = dict(r)
            ts = parse_ts(d["valid_from"])
            d["_ts"] = epoch_s(ts) if ts else 0
            d["_evidence"] = ev_by_id.get(d["decision_id"], [])
            out[("decision", d["decision_id"])] = d

    def _embed_query(self, text: str) -> list[float]:
        """LRU over query embeddings: agents repeat and refine queries."""
        if self.embedder is None:
            raise RuntimeError("embedder required for query embedding")
        key = f"{self.embedder.model_slug}\0{text}"
        hit = self._query_vectors.get(key)
        if hit is not None:
            self._query_vectors.move_to_end(key)
            return hit
        vec = self.embedder.embed_query(text)
        self._query_vectors[key] = vec
        if len(self._query_vectors) > QUERY_CACHE_SIZE:
            self._query_vectors.popitem(last=False)
        return vec

    def _get_reranker(self, *, allow_download: bool) -> BudgetedReranker | None:
        """Built on first use; a load failure degrades cleanly to unreranked search."""
        if (
            self._reranker is None
            and self._reranker_factory
            and allow_download not in self._reranker_failed
        ):
            try:
                inner = self._reranker_factory(allow_download)
            except Exception as exc:  # noqa: BLE001  # missing/corrupt reranker degrades cleanly
                log.warning("reranker unavailable: %s", type(exc).__name__)
                inner = None
            if inner is None:
                self._reranker_failed.add(allow_download)
            else:
                self._reranker = BudgetedReranker(inner)
        return self._reranker

    def _rerank(
        self,
        query: str,
        cands: list[_Candidate],
        rows: dict[tuple[str, str], dict[str, Any]],
        reranker: Reranker,
    ) -> list[_Candidate]:
        m = self.settings.search.rerank_top_m
        head, tail = cands[:m], cands[m:]
        passages = [_passage(rows[(c.kind, c.id)], c.kind) for c in head]
        scores = reranker.score(query, passages)
        order = sorted(range(len(head)), key=lambda i: (-scores[i], i))
        return [head[i] for i in order] + tail

    def _hit(
        self, rank: int, c: _Candidate, row: dict[str, Any], terms: Sequence[str]
    ) -> SearchHit:
        comps = ScoreComponents(
            lexical_rank=c.ranks.get("lex") or c.ranks.get("lex_decision"),
            dense_rank=c.ranks.get("dense") or c.ranks.get("dense_decision"),
            rrf=round(c.score, 6),
        )
        if c.kind == "chunk":
            return SearchHit(
                rank=rank,
                kind="chunk",
                id=c.id,
                score=round(c.score, 6),
                score_components=comps,
                title=row["title"],
                snippet=make_snippet(row["text"], terms),
                agent=row["agent"],
                session_id=row["session_id"],
                message_ids=json.loads(row["message_ids"]),
                repo_id=row["repo_id"],
                branch=row["branch"],
                branch_source=row["branch_source"],
                ts=parse_ts(row["ts_end"]),
            )
        ev = row["_evidence"]
        return SearchHit(
            rank=rank,
            kind="decision",
            id=c.id,
            score=round(c.score, 6),
            score_components=comps,
            title=row["title"],
            snippet=make_snippet(row["statement"], terms),
            status=row["status"],
            superseded_by=row["superseded_by"],
            agent=ev[0]["agent"] if ev else "manual",
            session_id=ev[0]["session_id"] if ev else None,
            message_ids=[e["message_id"] for e in ev],
            repo_id=row["repo_id"],
            branch=row["branch"],
            ts=parse_ts(row["valid_from"]),
        )

    def _lag(self) -> float | None:
        last = parse_ts(self.store.db.scalar("SELECT MAX(last_ingested_at) FROM ingest_files"))
        return round((utcnow() - last).total_seconds(), 1) if last else None
