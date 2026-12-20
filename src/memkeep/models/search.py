"""Search contracts (PRD section 5.7.1)."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from memkeep.models.canonical import BranchSource

AgentName = Literal["claude_code", "codex", "gemini_cli", "antigravity", "manual"]
HitKind = Literal["chunk", "decision"]
SearchMode = Literal["hybrid", "lexical", "semantic"]
RerankMode = Literal["auto", "on", "off"]

SEARCH_MEMORY_DESCRIPTION = (
    "Search local memory of past coding-agent sessions (Claude Code, Codex, Gemini/Antigravity) "
    "for the current repository. Returns excerpts and technical decisions with provenance. "
    "Discarded branches and superseded decisions are excluded by default. Use before reopening "
    "an architecture decision or repeating an investigation."
)


def _default_kinds() -> list[HitKind]:
    return ["chunk", "decision"]


class SearchMemoryInput(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    repo: str | None = None
    all_repos: bool = False
    cwd: str | None = None
    branch: str | None = None
    agents: list[AgentName] = Field(default_factory=list)
    kinds: list[HitKind] = Field(default_factory=_default_kinds)
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    mode: SearchMode = "hybrid"
    rerank: RerankMode = "auto"
    include_superseded: bool = False
    include_discarded: bool = False
    include_sidechains: bool = False
    limit: int = Field(default=8, ge=1, le=50)


# Internal name used by the search service.
SearchRequest = SearchMemoryInput


class ResolvedRepo(BaseModel):
    repo_id: str
    name: str
    branch_filter: str | None = None


class ScoreComponents(BaseModel):
    lexical_rank: int | None = None
    dense_rank: int | None = None
    rrf: float = 0.0
    rerank: float | None = None


class SearchHit(BaseModel):
    rank: int
    kind: HitKind
    id: str
    score: float
    score_components: ScoreComponents
    title: str | None = None
    snippet: str = Field(max_length=600)
    status: Literal["active", "superseded", "retracted", "pending_review"] | None = None
    superseded_by: str | None = None
    agent: AgentName | None = None
    session_id: str | None = None
    message_ids: list[str] = Field(default_factory=list)
    repo_id: str | None = None
    branch: str | None = None
    branch_source: BranchSource | None = None
    ts: AwareDatetime | None = None
    untrusted_content: bool = True


class SearchResponse(BaseModel):
    query: str
    resolved_repo: ResolvedRepo | None = None
    mode_used: SearchMode
    reranked: bool = False
    degraded: bool = False
    index_lag_seconds: float | None = None
    hits: list[SearchHit] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
