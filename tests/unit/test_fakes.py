"""Deterministic fakes used across the suite (no model download, no network)."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from memkeep.embed.base import Embedder
from memkeep.embed.fake import HashEmbedder


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_hash_embedder_is_deterministic_normalized_and_semantic_enough(
    fake_embedder: HashEmbedder,
) -> None:
    assert isinstance(fake_embedder, Embedder)
    assert fake_embedder.model_slug == "hash384"
    a, b, c = fake_embedder.embed_documents(
        ["usar sqlite-vec como banco vetorial", "qual banco vetorial usamos?", "pipeline de CI"]
    )
    assert len(a) == 384
    assert math.isclose(_dot(a, a), 1.0, rel_tol=1e-9)
    assert _dot(a, b) > _dot(a, c)
    assert fake_embedder.embed_query("usar sqlite-vec como banco vetorial") == a
    assert HashEmbedder(dim=384).embed_query("") == HashEmbedder(dim=384).embed_query("")


def test_fake_chat_model_replays_script(
    fake_chat_model: Callable[[list[str | dict[str, Any]]], Any],
) -> None:
    model = fake_chat_model([{"decision": "sqlite-vec"}, "texto livre"])
    assert model.invoke("primeira").content == '{"decision": "sqlite-vec"}'
    assert model.invoke("segunda").content == "texto livre"
