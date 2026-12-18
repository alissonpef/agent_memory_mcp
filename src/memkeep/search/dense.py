"""Dense retrieval over the Chroma collections (PRD 5.10)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from memkeep.search.lexical import ChunkFilter
from memkeep.store.vectors import VectorStore, Where, and_where
from memkeep.timeutil import epoch_s, parse_ts


def chunk_where(flt: ChunkFilter) -> Where | None:
    conds: list[dict[str, Any]] = [{"is_active": True}]
    if flt.repo_id is not None:
        conds.append({"repo_id": flt.repo_id})
    if flt.branch is not None:
        conds.append({"branch": flt.branch})
    if flt.agents:
        conds.append({"agent": {"$in": list(flt.agents)}})
    since = parse_ts(flt.since)
    until = parse_ts(flt.until)
    if since:
        conds.append({"ts_end": {"$gte": epoch_s(since)}})
    if until:
        conds.append({"ts_end": {"$lte": epoch_s(until)}})
    if not flt.include_sidechains:
        conds.append({"is_sidechain": False})
    return and_where(conds)


def decision_where(
    repo_id: str | None, statuses: Sequence[str], branch: str | None
) -> Where | None:
    conds: list[dict[str, Any]] = [{"status": {"$in": list(statuses)}}]
    if repo_id is not None:
        conds.append({"repo_id": repo_id})
    if branch is not None:
        conds.append({"$or": [{"branch": branch}, {"branch": ""}]})
    return and_where(conds)


def search(
    vectors: VectorStore, collection: str, qvec: Sequence[float], where: Where | None, n: int
) -> list[tuple[str, float]]:
    return vectors.query(collection, qvec, n, where)
