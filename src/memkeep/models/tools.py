"""Contracts of the remaining MCP tools (PRD section 5.7.3)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from memkeep.models.canonical import BranchSource
from memkeep.models.search import AgentName

ErrorCode = Literal[
    "REPO_NOT_FOUND",
    "REPO_AMBIGUOUS",
    "SESSION_NOT_FOUND",
    "DECISION_NOT_FOUND",
    "DAEMON_UNAVAILABLE",
    "INVALID_ARGUMENT",
    "CLOUD_LLM_BLOCKED",
    "INTERNAL",
]


class ListSessionsInput(BaseModel):
    repo: str | None = None
    cwd: str | None = None
    branch: str | None = None
    agents: list[AgentName] = Field(default_factory=list)
    since: AwareDatetime | None = None
    limit: int = Field(default=20, ge=1, le=200)


class SessionSummary(BaseModel):
    session_id: str
    agent: AgentName
    title: str | None = None
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    branch: str | None = None
    branch_source: BranchSource = "unknown"
    repo_id: str | None = None
    status: Literal["live", "closed"] = "closed"
    active_messages: int = 0
    discarded_messages: int = 0
    parent_session_id: str | None = None


class ListSessionsOutput(BaseModel):
    sessions: list[SessionSummary] = Field(default_factory=list)
    degraded: bool = False
    warnings: list[str] = Field(default_factory=list)


class SessionContextInput(BaseModel):
    session_id: str
    around_message_id: str | None = None
    window: int = Field(default=10, ge=1, le=40)
    include_discarded: bool = False


class ContextMessage(BaseModel):
    message_id: str
    role: str
    kind: str
    ts: AwareDatetime
    text: str
    is_active_branch: bool = True
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)


class SessionContextOutput(BaseModel):
    session: SessionSummary
    messages: list[ContextMessage] = Field(default_factory=list)
    untrusted_content: bool = True
    degraded: bool = False


class MemoryStatus(BaseModel):
    daemon: Literal["up", "degraded"]
    files_tracked: int = 0
    files_error: int = 0
    sessions: int = 0
    sessions_main: int = 0
    messages: int = 0
    chunks: int = 0
    chunks_embedded: int = 0
    embed_queue: int = 0
    decisions: int = 0
    last_ingest_at: AwareDatetime | None = None
    index_lag_seconds: float | None = None
    offline: bool = False
    llm_provider: str = "ollama"
    embedder: str | None = None
    unknown_types: dict[str, int] = Field(default_factory=dict)
    versions: dict[str, str] = Field(default_factory=dict)


class RememberInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    repo: str | None = None
    cwd: str | None = None
    branch: str | None = None
    kind: Literal["note", "decision"] = "note"
    topic: str | None = None
    title: str | None = Field(default=None, max_length=120)
    supersedes: list[str] = Field(default_factory=list)


class RememberOutput(BaseModel):
    id: str
    status: str
    superseded: list[str] = Field(default_factory=list)
    redactions: int = 0


class ToolErrorPayload(BaseModel):
    code: ErrorCode
    message: str
    candidates: list[str] = Field(default_factory=list)


class MemkeepToolError(Exception):
    """A tool failure with a stable code (PRD 5.7.3); never carries transcript content."""

    def __init__(self, code: ErrorCode, message: str, candidates: list[str] | None = None) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message
        self.candidates = candidates or []

    def payload(self) -> ToolErrorPayload:
        return ToolErrorPayload(code=self.code, message=self.message, candidates=self.candidates)
