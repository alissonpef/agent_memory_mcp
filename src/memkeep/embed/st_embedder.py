"""sentence-transformers embedder (CPU or CUDA), e5 prefixes handled here (PRD 5.10)."""

from __future__ import annotations

import re
from typing import Any

KNOWN_SLUGS = {
    "intfloat/multilingual-e5-small": "me5small",
    "intfloat/multilingual-e5-base": "me5base",
    "BAAI/bge-m3": "bgem3",
}


def model_slug(name: str) -> str:
    return KNOWN_SLUGS.get(name) or re.sub(r"[^a-z0-9]+", "", name.rsplit("/", 1)[-1].lower())[:40]


class SentenceTransformerEmbedder:
    def __init__(self, model: str, *, device: str = "auto", batch_size: int = 32) -> None:
        from sentence_transformers import SentenceTransformer  # noqa: PLC0415  # optional extra "ml"

        self.model_name = model
        self.model_slug = model_slug(model)
        self.batch_size = batch_size
        kwargs: dict[str, Any] = {}
        if device != "auto":
            kwargs["device"] = device
        self._model = SentenceTransformer(model, **kwargs)
        dim = self._model.get_sentence_embedding_dimension()
        self.dim = int(dim) if dim else 0
        self._e5 = "e5" in model.lower()

    def _encode(self, texts: list[str]) -> list[list[float]]:
        vecs = self._model.encode(
            texts, batch_size=self.batch_size, normalize_embeddings=True, show_progress_bar=False
        )
        return [list(map(float, v)) for v in vecs]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode([f"passage: {t}" if self._e5 else t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        return self._encode([f"query: {text}" if self._e5 else text])[0]
