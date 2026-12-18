"""Latency and memory measurements for ``memkeep bench`` (RNF-01, RNF-03, RNF-06).

Numbers come only from running the real code on the user's index; nothing is estimated.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import statistics
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from memkeep.models.handoff import HandoffInput
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import MemkeepToolError


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile (no interpolation), ``p`` in [0, 100]."""
    if not values:
        return math.nan
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def summarize(samples_ms: list[float]) -> dict[str, float | int]:
    return {
        "n": len(samples_ms),
        "p50_ms": round(percentile(samples_ms, 50), 2),
        "p95_ms": round(percentile(samples_ms, 95), 2),
        "max_ms": round(max(samples_ms), 2) if samples_ms else math.nan,
        "mean_ms": round(statistics.fmean(samples_ms), 2) if samples_ms else math.nan,
    }


def load_queries(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _timed(fn: Callable[[], Any]) -> float:
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000


def bench_search(
    backend: Any,
    queries: Iterable[dict[str, Any]],
    *,
    mode: str = "hybrid",
    rerank: str = "off",
    repeat: int = 1,
    warmup: int = 3,
) -> dict[str, Any]:
    reqs = []
    for q in queries:
        f = q.get("filters") or {}
        reqs.append(
            SearchMemoryInput.model_validate(
                {
                    "query": q["query"],
                    "repo": f.get("repo"),
                    "branch": f.get("branch"),
                    "mode": mode,
                    "rerank": rerank,
                }
            )
        )
    errors: dict[str, int] = {}
    for req in reqs[:warmup]:
        with contextlib.suppress(MemkeepToolError):
            backend.search(req)
    samples: list[float] = []
    modes: dict[str, int] = {}
    for _ in range(repeat):
        for req in reqs:
            try:
                t0 = time.perf_counter()
                res = backend.search(req)
                samples.append((time.perf_counter() - t0) * 1000)
                modes[res.mode_used] = modes.get(res.mode_used, 0) + 1
            except MemkeepToolError as exc:
                errors[exc.code] = errors.get(exc.code, 0) + 1
    return {
        "queries": len(reqs),
        "repeat": repeat,
        "mode": mode,
        "rerank": rerank,
        "modes_used": modes,
        "errors": errors,
        **summarize(samples),
    }


def bench_handoff(
    backend: Any, scopes: Iterable[tuple[str, str | None]], *, repeat: int = 3
) -> dict[str, Any]:
    samples: list[float] = []
    errors: dict[str, int] = {}
    scopes = list(scopes)
    for _ in range(repeat):
        for repo, branch in scopes:
            req = HandoffInput(repo=repo, branch=branch)
            try:
                samples.append(_timed(lambda req=req: backend.handoff(req)))  # type: ignore[misc]
            except MemkeepToolError as exc:
                errors[exc.code] = errors.get(exc.code, 0) + 1
    return {"scopes": len(scopes), "repeat": repeat, "errors": errors, **summarize(samples)}


def peak_rss_mb() -> float | None:
    """Peak resident memory of this process (Windows: peak working set; POSIX: ru_maxrss)."""
    try:
        import psutil

        info = psutil.Process(os.getpid()).memory_info()
        peak = getattr(info, "peak_wset", None)
        if peak:
            return round(float(peak) / 2**20, 1)
    except ImportError:
        pass
    try:
        import resource
        import sys

        getrusage: Any = getattr(resource, "getrusage")  # noqa: B009 - POSIX only
        rss = float(getrusage(getattr(resource, "RUSAGE_SELF")).ru_maxrss)  # noqa: B009
        return round(rss / 2**20 if sys.platform == "darwin" else rss / 2**10, 1)
    except ImportError:
        return None


def rss_mb() -> float | None:
    try:
        import psutil

        return round(float(psutil.Process(os.getpid()).memory_info().rss) / 2**20, 1)
    except ImportError:
        return None
