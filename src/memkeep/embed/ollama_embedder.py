"""Ollama embedder (local HTTP API ``/api/embed``)."""

from __future__ import annotations

import math
import re

import httpx


def ollama_slug(model: str) -> str:
    return "ollama" + re.sub(r"[^a-z0-9]+", "", model.lower())[:32]


class OllamaEmbedder:
    def __init__(
        self, model: str, *, base_url: str = "http://127.0.0.1:11434", timeout_s: float = 60
    ) -> None:
        self.model = model
        self.model_slug = ollama_slug(model)
        self._client = httpx.Client(base_url=base_url, timeout=timeout_s)
        self.dim = len(self.embed_query("dimension probe"))

    def _embed(self, texts: list[str]) -> list[list[float]]:
        resp = self._client.post("/api/embed", json={"model": self.model, "input": texts})
        resp.raise_for_status()
        out = []
        for v in resp.json()["embeddings"]:
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([float(x) / norm for x in v])
        return out

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._embed(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text])[0]
