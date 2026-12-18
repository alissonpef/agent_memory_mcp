"""IR and decision metrics (PRD 6.3). Pure functions: no I/O, no models."""

from __future__ import annotations

import math
from collections.abc import Collection, Sequence


def first_relevant_rank(ranked: Sequence[Collection[str]], relevant: Collection[str]) -> int | None:
    """1-based rank of the first item whose keys intersect ``relevant``."""
    rel = set(relevant)
    for i, keys in enumerate(ranked, start=1):
        if rel.intersection(keys):
            return i
    return None


def recall_at_k(ranked: Sequence[Collection[str]], relevant: Collection[str], k: int) -> float:
    """1.0 when at least one relevant id is in the top-k (the PRD's per-query recall)."""
    r = first_relevant_rank(ranked, relevant)
    return 1.0 if r is not None and r <= k else 0.0


def mrr_at_k(ranked: Sequence[Collection[str]], relevant: Collection[str], k: int = 10) -> float:
    r = first_relevant_rank(ranked, relevant)
    return 1.0 / r if r is not None and r <= k else 0.0


def ndcg_at_k(ranked: Sequence[Collection[str]], relevant: Collection[str], k: int = 10) -> float:
    """Binary gain; each relevant id counts once (the first item that carries it)."""
    rel = set(relevant)
    if not rel:
        return 0.0
    seen: set[str] = set()
    dcg = 0.0
    for i, keys in enumerate(ranked[:k], start=1):
        new = (rel & set(keys)) - seen
        if new:
            seen |= new
            dcg += 1.0 / math.log2(i + 1)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(rel), k) + 1))
    return dcg / ideal if ideal else 0.0


def current_vs_old(
    ranked_ids: Sequence[str], expected: str, must_not_above: Collection[str]
) -> bool:
    """The current decision is listed and above every listed superseded one."""
    if expected not in ranked_ids:
        return False
    pos = ranked_ids.index(expected)
    return all(ranked_ids.index(o) > pos for o in must_not_above if o in ranked_ids)


def prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f


def mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def calibrate_threshold(positives: Sequence[float], negatives: Sequence[float]) -> float:
    """Score threshold that best separates answerable (top-1 >= t) from unanswerable queries
    (balanced accuracy; ties go to the higher threshold)."""
    candidates = sorted({*positives, *negatives})
    if not candidates:
        return 0.0
    best_t, best = candidates[0], -1.0
    for t in candidates:
        tpr = mean([1.0 if s >= t else 0.0 for s in positives]) if positives else 0.0
        tnr = mean([1.0 if s < t else 0.0 for s in negatives]) if negatives else 0.0
        bal = (tpr + tnr) / 2
        if bal >= best:
            best, best_t = bal, t
    return best_t
