"""Assembly of the retrieval experiments of PRD 6.2 for a profile (``smoke`` or ``full``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import partial
from typing import Any

from memkeep.eval import retrieval as R
from memkeep.eval.corpus import EvalCorpus
from memkeep.search.rerank import CrossEncoderReranker, FakeReranker

log = logging.getLogger(__name__)

SMOKE = ("B0", "B1", "H1", "A1", "A2")
FULL = ("B0", "B1", "B1b", "B2", "B2b", "H1", "H2", "H3", "H4", "A1", "A2")
MINILM = "cross-encoder/ms-marco-MiniLM-L6-v2"
BGE_M3 = "BAAI/bge-m3"

DESCRIPTIONS = {
    "B0": "grep/substring (no RAG)",
    "B1": "BM25 (FTS5)",
    "B1b": "BM25 (bm25s)",
    "B2": "dense (primary embedder)",
    "B2b": "dense (bge-m3)",
    "H1": "RRF(B1, B2)",
    "H2": "RRF(B1, B2b)",
    "H3": "H1 + rerank bge-reranker-v2-m3",
    "H4": "H1 + rerank MiniLM-L6 (English only)",
    "A1": "H1 without active-branch resolution",
    "A2": "H1 without decision status",
}


def experiment_names(profile: str) -> tuple[str, ...]:
    return SMOKE if profile == "smoke" else FULL


def run_retrieval(
    corpus: EvalCorpus,
    queries: list[dict[str, Any]],
    names: tuple[str, ...],
    *,
    bge_corpus: Callable[[], EvalCorpus] | None = None,
    fake_rerank: bool = False,
) -> list[R.ExperimentResult]:
    """Run ``names`` in order. ``bge_corpus`` lazily builds the bge-m3 corpus (B2b, H2).
    ``fake_rerank`` swaps the cross-encoders for the offline fake (smoke runs)."""
    ctx = R.Context(corpus.services)
    # Poison probes: each poison token searched as a query inside every repo. A token that lives
    # only on an abandoned branch (or in the tool's own echo) must never come back.
    repo_names = [r[0] for r in corpus.services.db.query("SELECT name FROM repos")]
    probes = [
        {
            "qid": f"P-{t['token']}-{rn}",
            "type": "poison_probe",
            "query": t["token"],
            "filters": {"repo": rn},
        }
        for t in corpus.dataset.poison_tokens()
        for rn in repo_names
    ]
    base = R.make_service(corpus.services)
    base_old = R.search_runner(ctx, base, include_superseded=True)
    emb = f"{corpus.embedder_provider}:{corpus.embedder_model}"
    results: list[R.ExperimentResult] = []
    bge_cache: list[tuple[EvalCorpus, R.Context]] = []

    def bge() -> tuple[EvalCorpus, R.Context]:
        if not bge_cache:
            if bge_corpus is None:
                raise RuntimeError("bge-m3 corpus not requested")
            c = bge_corpus()
            bge_cache.append((c, R.Context(c.services)))
        return bge_cache[0]

    def reranker(model: str) -> Any:
        return FakeReranker() if fake_rerank else CrossEncoderReranker(model)

    def build(name: str) -> tuple[R.Runner, R.Runner | None]:
        if name == "B0":
            return R.grep_runner(ctx), None
        if name == "B1":
            return R.search_runner(ctx, base, mode="lexical"), R.search_runner(
                ctx, base, mode="lexical", include_superseded=True
            )
        if name == "B1b":
            return R.bm25s_runner(ctx), None
        if name == "B2":
            return R.search_runner(ctx, base, mode="semantic"), R.search_runner(
                ctx, base, mode="semantic", include_superseded=True
            )
        if name == "B2b":
            c, cx = bge()
            sv = R.make_service(c.services)
            return R.search_runner(cx, sv, mode="semantic"), None
        if name == "H1":
            return R.search_runner(ctx, base), base_old
        if name == "H2":
            c, cx = bge()
            sv = R.make_service(c.services)
            return R.search_runner(cx, sv), R.search_runner(cx, sv, include_superseded=True)
        if name in ("H3", "H4"):
            model = corpus.services.settings.search.rerank_model if name == "H3" else MINILM
            sv = R.make_service(corpus.services, reranker=reranker(model))
            return R.search_runner(ctx, sv, rerank="on"), R.search_runner(
                ctx, sv, rerank="on", include_superseded=True
            )
        if name == "A1":
            return R.search_runner(ctx, base, include_discarded=True), base_old
        if name == "A2":
            sv = R.make_service(corpus.services, status_aware=False)
            return R.search_runner(ctx, sv), R.search_runner(ctx, sv, include_superseded=True)
        raise ValueError(name)

    for name in names:
        params = {
            "experiment": name,
            "embedder": "BAAI/bge-m3" if name in ("B2b", "H2") else emb,
            "reranker": {"H3": "bge-reranker-v2-m3", "H4": "MiniLM-L6"}.get(name, "none")
            + ("(fake)" if fake_rerank and name in ("H3", "H4") else ""),
        }
        results.append(
            R.run_experiment(
                name,
                DESCRIPTIONS[name],
                partial(build, name),
                queries,
                params=params,
                probes=probes,
            )
        )
        log.info("experiment %s done", name)
    for c, _ in bge_cache:
        c.close()
    return results
