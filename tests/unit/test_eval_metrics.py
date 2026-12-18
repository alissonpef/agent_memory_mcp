"""IR and decision metrics (PRD 6.3): exact values on hand-made rankings."""

from __future__ import annotations

import math

import pytest

from memkeep.eval import metrics as M


def _r(*groups: str) -> list[frozenset[str]]:
    return [frozenset(g.split(",")) for g in groups]


def test_recall_mrr_ndcg() -> None:
    ranked = _r("a", "b", "c,d", "e")
    assert M.recall_at_k(ranked, {"c"}, 2) == 0.0
    assert M.recall_at_k(ranked, {"c"}, 3) == 1.0
    assert M.mrr_at_k(ranked, {"c", "e"}, 10) == 1 / 3
    assert M.mrr_at_k(ranked, {"zzz"}, 10) == 0.0
    assert M.mrr_at_k(ranked, {"e"}, 3) == 0.0  # beyond the cut-off
    # single relevant at rank 3: dcg = 1/log2(4); ideal = 1/log2(2)
    assert math.isclose(M.ndcg_at_k(ranked, {"c"}, 10), 1 / math.log2(4))
    # two relevant (rank 1 and rank 4): dcg = 1 + 1/log2(5), ideal = 1 + 1/log2(3)
    expected = (1 + 1 / math.log2(5)) / (1 + 1 / math.log2(3))
    assert math.isclose(M.ndcg_at_k(ranked, {"a", "e"}, 10), expected)
    assert M.ndcg_at_k(ranked, set(), 10) == 0.0


def test_ndcg_counts_a_relevant_id_once() -> None:
    ranked = _r("a", "a", "b")
    assert math.isclose(
        M.ndcg_at_k(ranked, {"a", "b"}, 10), (1 + 1 / math.log2(4)) / (1 + 1 / math.log2(3))
    )


def test_current_vs_old() -> None:
    assert M.current_vs_old(["D3", "D1"], "D3", ["D1"]) is True
    assert M.current_vs_old(["D1", "D3"], "D3", ["D1"]) is False
    assert M.current_vs_old(["D3"], "D3", ["D1"]) is True  # old one absent: fine
    assert M.current_vs_old(["D1"], "D3", ["D1"]) is False  # current one missing


def test_prf_and_threshold() -> None:
    assert M.prf(8, 2, 2) == pytest.approx((0.8, 0.8, 0.8))
    assert M.prf(0, 0, 0) == (0.0, 0.0, 0.0)
    t = M.calibrate_threshold([0.9, 0.8, 0.7], [0.2, 0.1])
    assert 0.2 < t <= 0.7
    assert M.calibrate_threshold([], []) == 0.0
