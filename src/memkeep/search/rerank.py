"""Rerankers (PRD 5.11): the lazy cross-encoder, a no-op, and a deterministic offline fake."""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from huggingface_hub import try_to_load_from_cache


class Reranker(Protocol):
    name: str

    def score(self, _query: str, passages: Sequence[str]) -> list[float]:
        """Relevance in [0, 1] per passage (sigmoid of the raw score)."""
        ...


class NoopReranker:
    name = "noop"

    def score(self, _query: str, passages: Sequence[str]) -> list[float]:
        return [0.0 for _ in passages]


MIN_TERM_LEN = 3


def overlap_score(query: str, passage: str) -> float:
    """Share of query terms present in the passage: a cheap deterministic relevance proxy."""
    q = {t for t in re.findall(r"\w+", query.casefold()) if len(t) >= MIN_TERM_LEN}
    if not q:
        return 0.0
    p = set(re.findall(r"\w+", passage.casefold()))
    return len(q & p) / len(q)


class FakeReranker:
    """Deterministic reranker for tests and the offline profile: a scoring function
    (default: query-term overlap, which needs no model and no network)."""

    name = "fake"

    def __init__(self, fn: Callable[[str, str], float] = overlap_score) -> None:
        self._fn = fn

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        return [self._fn(query, p) for p in passages]


class CrossEncoderReranker:
    """``sentence_transformers.CrossEncoder`` (optional extra ``ml``), v1."""

    def __init__(
        self, model: str, device: str = "auto", *, max_length: int = 384, batch_size: int = 8
    ) -> None:
        import torch  # noqa: PLC0415  # optional [ml] extra loaded lazily
        from sentence_transformers import (  # noqa: PLC0415  # optional [ml] extra loaded lazily
            CrossEncoder,
        )

        self.name = model
        self._batch = batch_size
        resolved = ("cuda" if torch.cuda.is_available() else "cpu") if device == "auto" else device
        self.device = resolved
        kwargs: dict[str, Any] = {"max_length": max_length, "device": resolved}
        if resolved.startswith("cuda"):
            kwargs["model_kwargs"] = {"torch_dtype": torch.float16}  # 217 ms vs ~9 s on CPU
        self._model = CrossEncoder(model, **kwargs)

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not passages:
            return []
        raw = self._model.predict(
            [(query, p) for p in passages], batch_size=self._batch, show_progress_bar=False
        )
        return [1 / (1 + math.exp(-max(-30.0, min(30.0, float(x))))) for x in raw]


class BudgetedReranker:
    """Wraps a reranker and tracks the measured cost per passage (EWMA), so ``rerank=auto``
    can decide whether top-M still fits the latency budget on this machine."""

    def __init__(self, inner: Reranker) -> None:
        self.inner = inner
        self.name = inner.name
        self.ms_per_passage: float | None = None
        self.calls = 0

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        t0 = time.perf_counter()
        out = self.inner.score(query, passages)
        if passages:
            ms = (time.perf_counter() - t0) * 1000 / len(passages)
            self.calls += 1
            prev = self.ms_per_passage
            self.ms_per_passage = ms if prev is None else 0.7 * prev + 0.3 * ms
        return out

    def fits(self, n_passages: int, budget_ms: float) -> bool:
        """Unmeasured counts as fitting (the first call measures it)."""
        return self.ms_per_passage is None or self.ms_per_passage * n_passages <= budget_ms


class RerankerNotInstalledError(RuntimeError):
    """``rerank=auto`` never downloads a ~2 GB model behind the user's back."""


def is_model_cached(model: str) -> bool:
    if Path(model).exists():
        return True
    cache_dir = os.environ.get("HF_HUB_CACHE") or (
        str(Path(os.environ["HF_HOME"]) / "hub") if os.environ.get("HF_HOME") else None
    )
    try:
        return isinstance(try_to_load_from_cache(model, "config.json", cache_dir=cache_dir), str)
    except Exception:  # noqa: BLE001  # cache check failure falls back to not cached
        return False


def make_reranker(
    model: str, *, provider: str, device: str = "auto", allow_download: bool = True
) -> Reranker:
    """``provider="fake"`` (the offline profile) gives the overlap fake; anything else loads the
    cross-encoder, downloading it only when ``allow_download`` (``rerank=on``). Raises when the
    model cannot be loaded; callers degrade to no rerank."""
    if provider == "fake":
        return FakeReranker()
    if not allow_download and not is_model_cached(model):
        raise RerankerNotInstalledError(model)
    return CrossEncoderReranker(model, device)
