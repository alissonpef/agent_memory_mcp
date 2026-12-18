"""``SearchService.search(SearchRequest) -> SearchResponse`` (PRD 5.7.1, 5.9 to 5.11).

Four rankers enter one Reciprocal Rank Fusion: lexical chunks, dense chunks, lexical decisions
and dense decisions (DECISIONS D-019). Superseded decisions are excluded unless asked for, and
then never rank above the decision that replaced them. Ties: decision first, then most recent.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from memkeep.config import Settings
from memkeep.embed.base import Embedder
from memkeep.ingest.gitinfo import git_facts, repo_id_for_path, repo_id_for_remote
from memkeep.models.canonical import Repo
from memkeep.models.search import (
    ResolvedRepo,
    ScoreComponents,
    SearchHit,
    SearchMode,
    SearchRequest,
    SearchResponse,
)
from memkeep.models.tools import MemkeepToolError
from memkeep.paths import normalize_path
from memkeep.search import dense, lexical
from memkeep.search.fusion import rrf
from memkeep.search.rerank import BudgetedReranker, Reranker
from memkeep.store.repo import Store
from memkeep.store.vectors import CHUNKS_PREFIX, DECISIONS_PREFIX, VectorStore, collection_name
from memkeep.timeutil import epoch_s, parse_ts, to_iso, utcnow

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
CURRENT_BRANCH = "@current"


# ---------------------------------------------------------------------------------- repo
def _ancestors(path_norm: str) -> list[str]:
    out = [path_norm]
    cur = path_norm
    while "/" in cur.strip("/"):
        cur = cur.rsplit("/", 1)[0]
        if not cur or cur.endswith(":"):
            break
        out.append(cur)
    return out


def repo_for_path(store: Store, path: str) -> str | None:
    for i, prefix in enumerate(_ancestors(normalize_path(path))):
        rid = store.repo_for_alias(prefix)
        if rid and (i == 0 or rid.startswith("git:")):
            return rid
    facts = git_facts(path)
    if facts is not None:
        rid = (
            repo_id_for_remote(facts.remote) if facts.remote else repo_id_for_path(str(facts.root))
        )
        if store.get_repo(rid) is not None:
            return rid
    return None


def resolve_repo(
    store: Store, repo: str | None, cwd: str | None, fallback_cwd: str | None = None
) -> Repo:
    """``repo`` → ``cwd`` → the shim's cwd → the only repo → ``REPO_AMBIGUOUS`` (PRD 5.7)."""
    if repo:
        found = store.get_repo(repo)
        if found is not None:
            return found
        named = store.repos_by_name(repo)
        if len(named) == 1:
            return named[0]
        git_named = [r for r in named if r.repo_id.startswith("git:")]
        if len(git_named) == 1:
            # path: twins of a git repo are aliases waiting for reconcile (D-021, D-028)
            return git_named[0]
        if len(named) > 1:
            raise MemkeepToolError(
                "REPO_AMBIGUOUS",
                f"{len(named)} repositories are named {repo!r}",
                [r.repo_id for r in named][:10],
            )
        rid = repo_for_path(store, repo)
        if rid:
            return store.get_repo(rid) or _missing(repo)
        _missing(repo)
    if cwd:
        rid = repo_for_path(store, cwd)
        if rid is None:
            raise MemkeepToolError("REPO_NOT_FOUND", "no indexed repository contains this cwd")
        return store.get_repo(rid) or _missing(cwd)
    if fallback_cwd:
        rid = repo_for_path(store, fallback_cwd)
        if rid:
            found = store.get_repo(rid)
            if found is not None:
                return found
    repos = store.list_repos()
    if len(repos) == 1:
        return repos[0]
    if not repos:
        raise MemkeepToolError("REPO_NOT_FOUND", "the index has no repositories yet")
    raise MemkeepToolError(
        "REPO_AMBIGUOUS", "pass repo or cwd", [f"{r.name} ({r.repo_id})" for r in repos][:10]
    )


def _missing(ref: str) -> Repo:
    raise MemkeepToolError("REPO_NOT_FOUND", f"repository not found: {ref}")


def resolve_branch(branch: str | None, cwd: str | None) -> tuple[str | None, list[str]]:
    if branch != CURRENT_BRANCH:
        return branch, []
    facts = git_facts(cwd) if cwd else None
    if facts and facts.branch:
        return facts.branch, []
    return None, [
        "branch_unresolved: @current needs a cwd inside a git checkout; searching all branches"
    ]


# ---------------------------------------------------------------------------------- snippets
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


class SearchService:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        *,
        vectors: VectorStore | None = None,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        reranker_factory: Callable[[bool], Reranker | None] | None = None,
        degraded: bool = False,
        status_aware: bool = True,
    ) -> None:
        # ``status_aware=False`` is the A2 ablation of the eval: decision status is ignored.
        self.status_aware = status_aware
        self.store = store
        self.settings = settings
        self.vectors = vectors
        self.embedder = embedder
        self._reranker = BudgetedReranker(reranker) if reranker is not None else None
        self._reranker_factory = None if degraded else reranker_factory
        self._query_vectors: OrderedDict[str, list[float]] = OrderedDict()
        self._reranker_failed: set[bool] = set()  # allow_download values already tried
        self.degraded = degraded

    def search(self, req: SearchRequest, *, fallback_cwd: str | None = None) -> SearchResponse:
        cfg = self.settings.search
        repo = None if req.all_repos else resolve_repo(self.store, req.repo, req.cwd, fallback_cwd)
        repo_id = repo.repo_id if repo is not None else None
        branch, warnings = resolve_branch(req.branch, req.cwd or fallback_cwd)
        dense_ok = self.vectors is not None and self.embedder is not None and not self.degraded
        mode: SearchMode = req.mode
        if mode != "lexical" and not dense_ok:
            if not self.degraded:
                warnings.append("dense_unavailable: answering with lexical search only")
            mode = "lexical"
        use_lex = mode in ("hybrid", "lexical")
        use_dense = mode in ("hybrid", "semantic")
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
        rankings: dict[str, list[tuple[str, str]]] = {}
        _progress(1, "Preparação concluída. Procurando conversas e decisões.")
        qvec: list[float] | None = None
        if use_dense:
            assert self.embedder is not None
            qvec = self._embed_query(req.query)
        if "chunk" in req.kinds:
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
        if "decision" in req.kinds:
            if use_lex:
                lex_d = lexical.search_decisions(
                    self.store.db,
                    req.query,
                    repo_id=repo_id,
                    statuses=statuses,
                    branch=branch,
                    limit=cfg.n_lex,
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
                    dense.decision_where(repo_id, statuses, branch),
                    cfg.n_dense,
                )
                rankings["dense_decision"] = [
                    ("decision", d) for d in self._valid_decisions([d for d, _ in hits], req)
                ]
        _progress(2, "Conteúdo localizado. Ordenando os resultados.")
        weights = {
            "lex": cfg.w_lex,
            "lex_decision": cfg.w_lex,
            "dense": cfg.w_dense,
            "dense_decision": cfg.w_dense,
        }
        fused = rrf(rankings, weights, cfg.rrf_k)
        cands = [
            _Candidate(kind=str(k[0]), id=str(k[1]), score=f.score, ranks=f.ranks)  # type: ignore[index]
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
        reranked = False
        if req.rerank != "off" and cands:
            rr = self._get_reranker(allow_download=req.rerank == "on")
            m = min(self.settings.search.rerank_top_m, len(cands))
            if rr is None:
                if req.rerank == "on":
                    warnings.append("reranker_unavailable")
            elif req.rerank == "auto" and not rr.fits(m, self.settings.search.rerank_budget_ms):
                warnings.append("rerank_skipped_over_budget")
            else:
                cands, reranked = self._rerank(req.query, cands, rows, rr), True
                if with_old and self.status_aware:  # the reranker must not lift a superseded one
                    cands = _superseded_below(cands, rows)
        _progress(3, "Ordenação concluída. Preparando os trechos.")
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

    # ------------------------------------------------------------------ helpers
    def _valid_decisions(self, ids: list[str], req: SearchRequest) -> list[str]:
        if not ids or not (req.since or req.until):
            return ids
        out = []
        for did in ids:
            row = self.store.db.query_one(
                "SELECT valid_from, valid_to FROM decisions WHERE decision_id = ?", (did,)
            )
            if row is None:
                continue
            vf, vt = parse_ts(row[0]), parse_ts(row[1])
            if req.until and vf and vf > req.until:
                continue
            if req.since and vt and vt < req.since:
                continue
            out.append(did)
        return out

    def _dense_coverage(self, flt: lexical.ChunkFilter) -> list[str]:
        where, params = flt.sql("c")
        row = self.store.db.query_one(
            "SELECT COUNT(*), SUM(c.embedded_model IS NOT NULL) FROM chunks c "
            f"WHERE {where} AND c.is_active = 1",
            params,
        )
        total, done = (row[0], row[1] or 0) if row else (0, 0)
        if total and done / total < DENSE_COMPLETE_RATIO:
            return ["dense_index_incomplete"]
        return []

    def _load(self, cands: list[_Candidate]) -> dict[tuple[str, str], dict[str, Any]]:
        out: dict[tuple[str, str], dict[str, Any]] = {}
        chunk_ids = [c.id for c in cands if c.kind == "chunk"]
        for i in range(0, len(chunk_ids), 500):
            part = chunk_ids[i : i + 500]
            for r in self.store.db.query(
                f"""SELECT c.*, s.branch_source FROM chunks c
                    JOIN sessions s ON s.session_id = c.session_id
                    WHERE c.chunk_id IN ({", ".join("?" for _ in part)}) AND s.tombstoned = 0""",
                part,
            ):
                d = dict(r)
                ts = parse_ts(d["ts_end"])
                d["_ts"] = epoch_s(ts) if ts else 0
                out[("chunk", d["chunk_id"])] = d
        for c in cands:
            if c.kind != "decision":
                continue
            drow = self.store.db.query_one("SELECT * FROM decisions WHERE decision_id = ?", (c.id,))
            if drow is None:
                continue
            d = dict(drow)
            ts = parse_ts(d["valid_from"])
            d["_ts"] = epoch_s(ts) if ts else 0
            ev = self.store.db.query(
                """SELECT e.message_id, m.session_id, m.agent FROM decision_evidence e
                   JOIN messages m ON m.message_id = e.message_id
                   WHERE e.decision_id = ? ORDER BY m.ts""",
                (c.id,),
            )
            d["_evidence"] = [dict(x) for x in ev]
            out[("decision", c.id)] = d
        return out

    def _embed_query(self, text: str) -> list[float]:
        """LRU over query embeddings: agents repeat and refine queries, and a CPU embedding is
        the largest single cost of a dense search."""
        assert self.embedder is not None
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
        """Built on first use (loading a cross-encoder is slow); a load failure means no
        rerank, not a failed search. ``auto`` only uses a model that is already on disk."""
        if (
            self._reranker is None
            and self._reranker_factory
            and allow_download not in self._reranker_failed
        ):
            try:
                inner = self._reranker_factory(allow_download)
            except Exception as exc:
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


def _passage(row: dict[str, Any], kind: str) -> str:
    if kind == "chunk":
        return f"{row.get('title') or ''}\n{row['text']}"[:2000]
    return f"{row['title']}\n{row['statement']}"[:2000]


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
