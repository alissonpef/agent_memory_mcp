"""Deterministic feature-hashing embedder for CI (no model download, no GPU)."""

from __future__ import annotations

import hashlib
import math
import re
from itertools import pairwise

DEFAULT_DIM = 384
MIN_DIM = 8
_TOKEN_RE = re.compile(r"[\w.-]+", re.UNICODE)


def _features(text: str) -> list[str]:
    tokens = [t.casefold() for t in _TOKEN_RE.findall(text)]
    feats = list(tokens)
    feats += [f"{a} {b}" for a, b in pairwise(tokens)]
    for tok in tokens:
        padded = f"<{tok}>"
        feats += [f"#{padded[i : i + 3]}" for i in range(max(1, len(padded) - 2))]
    return feats


def hash_slug(dim: int = DEFAULT_DIM) -> str:
    return f"hash{dim}"


class HashEmbedder:
    """Signed feature hashing of words, word bigrams and character trigrams.

    Texts that share identifiers or words end up close in cosine space, which is enough to
    exercise the dense path of the hybrid search deterministically.
    """

    def __init__(self, dim: int = DEFAULT_DIM) -> None:
        if dim < MIN_DIM:
            raise ValueError(f"dim must be >= {MIN_DIM}")
        self.dim = dim
        self.model_slug = hash_slug(dim)

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feat in _features(text):
            h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(h[:4], "little") % self.dim
            sign = 1.0 if h[4] & 1 else -1.0
            weight = 0.5 if feat.startswith("#") else 1.0
            vec[idx] += sign * weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            vec[0] = 1.0
            return vec
        return [v / norm for v in vec]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)
