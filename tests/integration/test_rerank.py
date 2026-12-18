"""Reranker (Phase 2): top-M ordering, the ``auto`` budget, and no silent model download."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.models.search import SearchRequest
from memkeep.search.rerank import (
    BudgetedReranker,
    FakeReranker,
    RerankerNotInstalledError,
    make_reranker,
    overlap_score,
)
from memkeep.search.service import SearchRuntime, SearchService

QUERY = "banco vetorial"


def _svc(base: Services, **kw: Any) -> SearchService:
    reranker = kw.get("reranker")
    reranker_factory = kw.get("reranker_factory")
    return SearchService(
        base.store,
        base.settings,
        SearchRuntime(
            vectors=base.vectors,
            embedder=base.embedder,
            reranker=reranker,  # type: ignore[arg-type]
            reranker_factory=reranker_factory,  # type: ignore[arg-type]
        ),
    )


def _req(rerank: str = "on", limit: int = 10) -> SearchRequest:
    return SearchRequest(query=QUERY, repo="acme-billing", rerank=rerank, limit=limit)  # type: ignore[arg-type]


def test_overlap_score_counts_query_terms() -> None:
    assert overlap_score("banco vetorial", "usar o banco vetorial local") == 1.0
    assert overlap_score("banco vetorial", "nada a ver") == 0.0
    assert overlap_score("a de", "qualquer coisa") == 0.0  # only stop-length terms


def test_rerank_reorders_only_the_top_m(seeded: Services) -> None:
    plain = _svc(seeded).search(_req("off", limit=30), fallback_cwd="")
    top_m = seeded.settings.search.rerank_top_m
    assert len(plain.hits) > top_m
    ids = [h.id for h in plain.hits]
    # Score the plain #1 lowest and the plain #2 highest inside the top-M: they must swap.
    first_txt = {h.id: h.snippet for h in plain.hits}
    worst = ids[0]
    rr = FakeReranker(lambda q, p: 0.0 if p.startswith(_head(first_txt[worst])) else 1.0)
    out = _svc(seeded, reranker=rr).search(_req("on", limit=30), fallback_cwd="")
    assert out.reranked is True
    got = [h.id for h in out.hits]
    assert got[top_m - 1] == worst or worst in got[:top_m]
    assert got[0] != worst
    assert got[top_m:] == ids[top_m:]  # the tail keeps the RRF order
    assert sorted(got) == sorted(ids)


def _head(snippet: str) -> str:
    return snippet.replace("[", "").replace("]", "")[:15]


def test_rerank_off_and_missing_reranker(seeded: Services) -> None:
    rr = FakeReranker(lambda q, p: 0.5)
    off = _svc(seeded, reranker=rr).search(_req("off"), fallback_cwd="")
    assert off.reranked is False
    on_without = _svc(seeded).search(_req("on"), fallback_cwd="")
    assert on_without.reranked is False and "reranker_unavailable" in on_without.warnings
    auto_without = _svc(seeded).search(_req("auto"), fallback_cwd="")
    assert auto_without.reranked is False and "reranker_unavailable" not in auto_without.warnings


def test_auto_skips_when_measured_cost_exceeds_budget(seeded: Services) -> None:
    class Slow:
        name = "slow"

        def score(self, query: str, passages: Sequence[str]) -> list[float]:
            return [0.0 for _ in passages]

    svc = _svc(seeded, reranker=Slow())
    assert svc._reranker is not None
    svc.settings = seeded.settings.model_copy(deep=True)
    svc.settings.search.rerank_budget_ms = 100
    svc._reranker.ms_per_passage = 50.0  # 20 passages x 50 ms = 1 s > 100 ms
    out = svc.search(_req("auto"), fallback_cwd="")
    assert out.reranked is False and "rerank_skipped_over_budget" in out.warnings
    assert svc.search(_req("on"), fallback_cwd="").reranked is True  # "on" ignores the budget
    svc._reranker.ms_per_passage = 0.001
    assert svc.search(_req("auto"), fallback_cwd="").reranked is True


def test_budgeted_reranker_measures_cost() -> None:
    rr = BudgetedReranker(FakeReranker())
    assert rr.fits(20, 1) is True  # unmeasured: the first call measures
    rr.score("a b c", ["a", "b"])
    assert rr.ms_per_passage is not None and rr.calls == 1
    rr.ms_per_passage = 100.0
    assert rr.fits(10, 1200) is True and rr.fits(13, 1200) is False


def test_factory_failure_degrades_without_failing_search(seeded: Services) -> None:
    calls: list[bool] = []

    def boom(allow_download: bool) -> FakeReranker:
        calls.append(allow_download)
        raise RuntimeError("no model")

    svc = _svc(seeded, reranker_factory=boom)
    out = svc.search(_req("on"), fallback_cwd="")
    assert out.reranked is False and out.hits
    svc.search(_req("on"), fallback_cwd="")
    assert calls == [True]  # a failure is not retried on every query
    svc.search(_req("auto"), fallback_cwd="")
    assert calls == [True, False]  # auto is a different attempt (it never downloads)


def test_auto_never_downloads_a_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path / "empty_hf"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "empty_hf" / "hub"))
    with pytest.raises(RerankerNotInstalledError):
        make_reranker(
            "BAAI/bge-reranker-v2-m3", provider="sentence_transformers", allow_download=False
        )
    assert make_reranker("x", provider="fake", allow_download=False).name == "fake"


def test_backend_search_uses_fake_reranker_in_offline_profile(seeded: Services) -> None:
    res = LocalBackend(seeded, fallback_cwd="").search(
        SearchRequest(query=QUERY, repo="acme-billing", rerank="on")
    )
    assert res.reranked is True and res.hits[0].id == "D-acme-003"


def test_reranker_never_lifts_a_superseded_decision_above_its_successor(seeded: Services) -> None:
    """Regression: the superseded-below-successor rule ran before the rerank, so a reranker that
    liked the old decision put it back on top."""

    def likes_old(query: str, passage: str) -> float:
        return 1.0 if "ChromaDB" in passage else 0.0

    req = SearchRequest(
        query=QUERY, repo="acme-billing", rerank="on", include_superseded=True, limit=10
    )
    out = _svc(seeded, reranker=FakeReranker(likes_old)).search(req, fallback_cwd="")
    ids = [h.id for h in out.hits if h.kind == "decision"]
    assert out.reranked is True
    assert ids.index("D-acme-003") < ids.index("D-acme-001")


def test_query_embedding_is_cached_per_query(seeded: Services) -> None:
    class Counting:
        model_slug = seeded.embedder.model_slug
        dim = seeded.embedder.dim
        calls = 0

        def embed_query(self, text: str) -> list[float]:
            Counting.calls += 1
            return seeded.embedder.embed_query(text)

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return seeded.embedder.embed_documents(texts)

    svc = SearchService(
        seeded.store,
        seeded.settings,
        SearchRuntime(vectors=seeded.vectors, embedder=Counting()),
    )
    for _ in range(3):
        svc.search(_req("off"), fallback_cwd="")
    assert Counting.calls == 1
    svc.search(
        SearchRequest(query="outra consulta", repo="acme-billing", rerank="off"), fallback_cwd=""
    )
    assert Counting.calls == 2
