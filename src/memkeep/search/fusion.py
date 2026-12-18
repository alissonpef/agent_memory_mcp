"""Reciprocal Rank Fusion (Cormack, Clarke & Büttcher, SIGIR 2009), PRD 5.11."""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field


@dataclass
class Fused:
    key: Hashable
    score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)


def rrf(
    rankings: Mapping[str, Sequence[Hashable]], weights: Mapping[str, float], k: int = 60
) -> dict[Hashable, Fused]:
    """``score(d) = Σ_r w_r / (k + rank_r(d))`` with ranks starting at 1; absent = no term."""
    out: dict[Hashable, Fused] = {}
    for name, ranked in rankings.items():
        w = weights.get(name, 1.0)
        for rank, key in enumerate(ranked, start=1):
            f = out.setdefault(key, Fused(key))
            if name in f.ranks:
                continue  # duplicate in one list: keep the best rank
            f.ranks[name] = rank
            f.score += w / (k + rank)
    return out
