"""Graph state schema and routing constants for decision consolidation."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

AUTO_MIN = 0.8
REVIEW_MIN = 0.5
AUTO_RELATIONS = {"new", "duplicates", "supersedes", "refines"}
MESSAGE_COLUMNS = "message_id, role, kind, text, tool_calls_json, ts"


class State(TypedDict, total=False):
    session_id: str
    repo_id: str
    branch: str | None
    thread: str
    since: str | None
    segments: list[list[str]]
    seg_idx: int
    raw: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    cand_idx: int
    similar: list[str]
    judgement: dict[str, Any] | None
    route: str
    discards: Annotated[list[str], operator.add]
    stats: dict[str, int]


def bump_stat(state: State, key: str, n: int = 1) -> dict[str, int]:
    stats = dict(state.get("stats") or {})
    stats[key] = stats.get(key, 0) + n
    return stats


def with_stat(state: State, key: str) -> State:
    return {**state, "stats": bump_stat(state, key)}
