"""Vector stores (PRD 5.10): ``VectorStore`` protocol, ``ChromaStore`` and ``InMemoryVectorStore``.

Embeddings are always computed by memkeep's own ``Embedder`` (never by a Chroma embedding
function), and the distance is cosine (Chroma 1.x ``configuration={"hnsw": {"space": "cosine"}}``,
validated by ``tests/contract/test_library_contracts.py``). Only the daemon writes to Chroma
(``PersistentClient`` is not process safe, ADR-001).
"""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

Metadata = Mapping[str, str | int | float | bool]
Where = dict[str, Any]

CHUNKS_PREFIX = "chunks"
DECISIONS_PREFIX = "decisions"
SCHEMA_SUFFIX = "v1"


def collection_name(prefix: str, model_slug: str) -> str:
    return f"{prefix}__{model_slug}__{SCHEMA_SUFFIX}"


def and_where(conditions: Sequence[Where]) -> Where | None:
    """Chroma rejects ``$and`` with fewer than two members."""
    conds = [c for c in conditions if c]
    if not conds:
        return None
    if len(conds) == 1:
        return conds[0]
    return {"$and": conds}


class VectorStore(Protocol):
    def upsert(
        self,
        collection: str,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        metadatas: Sequence[Metadata],
    ) -> None: ...

    def delete(self, collection: str, ids: Sequence[str]) -> None: ...

    def query(
        self, collection: str, embedding: Sequence[float], n: int, where: Where | None = None
    ) -> list[tuple[str, float]]:
        """``(id, cosine_distance)`` sorted by distance (smaller = closer)."""
        ...

    def count(self, collection: str) -> int: ...

    def drop(self, collection: str) -> None: ...


# ---------------------------------------------------------------------------------- in memory
def _match(meta: Metadata, where: Where | None) -> bool:
    if not where:
        return True
    for key, cond in where.items():
        if key == "$and":
            if not all(_match(meta, c) for c in cond):
                return False
            continue
        if key == "$or":
            if not any(_match(meta, c) for c in cond):
                return False
            continue
        value = meta.get(key)
        if isinstance(cond, dict):
            for op, ref in cond.items():
                if not _op(op, value, ref):
                    return False
        elif value != cond:
            return False
    return True


def _op(op: str, value: Any, ref: Any) -> bool:
    if op == "$eq":
        return bool(value == ref)
    if op == "$ne":
        return bool(value != ref)
    if op == "$in":
        return value in ref
    if op == "$nin":
        return value not in ref
    if value is None:
        return False
    if op == "$gt":
        return bool(value > ref)
    if op == "$gte":
        return bool(value >= ref)
    if op == "$lt":
        return bool(value < ref)
    if op == "$lte":
        return bool(value <= ref)
    raise ValueError(f"unsupported where operator: {op}")


class InMemoryVectorStore:
    """Exact cosine search; same filter semantics as Chroma for the operators memkeep uses."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, tuple[list[float], dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    def upsert(
        self,
        collection: str,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        metadatas: Sequence[Metadata],
    ) -> None:
        with self._lock:
            col = self._data.setdefault(collection, {})
            for i, e, m in zip(ids, embeddings, metadatas, strict=True):
                col[i] = (_normalize(e), dict(m))

    def delete(self, collection: str, ids: Sequence[str]) -> None:
        with self._lock:
            col = self._data.get(collection, {})
            for i in ids:
                col.pop(i, None)

    def query(
        self, collection: str, embedding: Sequence[float], n: int, where: Where | None = None
    ) -> list[tuple[str, float]]:
        q = _normalize(embedding)
        with self._lock:
            items = list(self._data.get(collection, {}).items())
        scored = [
            (i, 1.0 - sum(a * b for a, b in zip(q, v, strict=True)))
            for i, (v, m) in items
            if _match(m, where)
        ]
        scored.sort(key=lambda t: (t[1], t[0]))
        return scored[:n]

    def count(self, collection: str) -> int:
        return len(self._data.get(collection, {}))

    def drop(self, collection: str) -> None:
        with self._lock:
            self._data.pop(collection, None)

    def clone(self) -> InMemoryVectorStore:
        other = InMemoryVectorStore()
        with self._lock:
            other._data = {
                c: {i: (list(v), dict(m)) for i, (v, m) in col.items()}
                for c, col in self._data.items()
            }
        return other

    def metadata(self, collection: str, id_: str) -> dict[str, Any] | None:
        item = self._data.get(collection, {}).get(id_)
        return dict(item[1]) if item else None


def _normalize(v: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [float(x) / norm for x in v]


# ---------------------------------------------------------------------------------- chroma
class ChromaStore:
    def __init__(self, path: Path) -> None:
        import chromadb
        from chromadb.config import Settings

        path.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(
            path=str(path), settings=Settings(anonymized_telemetry=False, allow_reset=False)
        )
        self._cols: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _col(self, name: str) -> Any:
        with self._lock:
            col = self._cols.get(name)
            if col is None:
                col = self._client.get_or_create_collection(
                    name=name, configuration={"hnsw": {"space": "cosine"}}
                )
                self._cols[name] = col
            return col

    def upsert(
        self,
        collection: str,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        metadatas: Sequence[Metadata],
    ) -> None:
        if ids:
            self._col(collection).upsert(
                ids=list(ids),
                embeddings=[list(e) for e in embeddings],
                metadatas=[dict(m) for m in metadatas],
            )

    def delete(self, collection: str, ids: Sequence[str]) -> None:
        if ids:
            self._col(collection).delete(ids=list(ids))

    def query(
        self, collection: str, embedding: Sequence[float], n: int, where: Where | None = None
    ) -> list[tuple[str, float]]:
        col = self._col(collection)
        if col.count() == 0:
            return []
        res = col.query(
            query_embeddings=[list(embedding)],
            n_results=n,
            where=where or None,
            include=["distances"],
        )
        ids = res["ids"][0] if res.get("ids") else []
        dists = res["distances"][0] if res.get("distances") else []
        return [(i, float(d)) for i, d in zip(ids, dists, strict=True)]

    def count(self, collection: str) -> int:
        return int(self._col(collection).count())

    def drop(self, collection: str) -> None:
        with self._lock:
            self._cols.pop(collection, None)
            try:
                self._client.delete_collection(collection)
            except Exception:  # missing collection: nothing to drop
                return
