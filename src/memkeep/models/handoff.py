"""Handoff document contract (PRD sections 5.7.2 and 5.13)."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, Field

from memkeep.models.canonical import BranchSource
from memkeep.models.search import AgentName

GET_HANDOFF_DESCRIPTION = (
    "Generate a handoff document to continue work on this repository/branch in another agent: "
    "current objective, state, active and superseded decisions, files touched, recent commands, "
    "open items, and next steps, with provenance. Deterministic and local."
)


class HandoffInput(BaseModel):
    repo: str | None = None
    cwd: str | None = None
    branch: str | None = "@current"
    session_id: str | None = None
    from_agents: list[Literal["claude_code", "codex", "gemini_cli", "antigravity"]] = Field(
        default_factory=list
    )
    lookback_sessions: int = Field(default=3, ge=1, le=10)
    max_tokens: int = Field(default=4000, ge=500, le=8000)
    format: Literal["markdown", "json", "both"] = "both"
    summary_mode: Literal["extractive", "llm"] = "extractive"


class HandoffRepo(BaseModel):
    repo_id: str
    name: str


class BaseSession(BaseModel):
    session_id: str
    agent: AgentName
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    status: Literal["live", "closed"]
    active_messages: int
    discarded_messages: int


class SourcedText(BaseModel):
    text: str
    source_message_id: str | None = None


class CurrentState(BaseModel):
    text: str
    source_message_ids: list[str] = Field(default_factory=list)


class ActiveDecisionItem(BaseModel):
    decision_id: str
    title: str
    statement: str = ""
    since: AwareDatetime
    evidence: str


class SupersededItem(BaseModel):
    decision_id: str
    title: str
    superseded_by: str
    superseded_by_title: str = ""
    at: AwareDatetime


class FileTouched(BaseModel):
    path: str
    ops: list[str]
    last_ts: AwareDatetime
    count: int


class CommandItem(BaseModel):
    command: str
    exit_code: int | None = None
    ts: AwareDatetime


class OpenItem(BaseModel):
    text: str
    source: Literal["todo_tool", "last_assistant", "user_request"]
    source_message_id: str | None = None


class NextStep(BaseModel):
    text: str
    source_message_id: str | None = None


class Handoff(BaseModel):
    handoff_id: str
    generated_at: AwareDatetime
    repo: HandoffRepo
    branch: str | None = None
    branch_source: BranchSource = "unknown"
    base_session: BaseSession | None = None
    objective: SourcedText | None = None
    current_state: CurrentState | None = None
    active_decisions: list[ActiveDecisionItem] = Field(default_factory=list)
    recently_superseded: list[SupersededItem] = Field(default_factory=list)
    files_touched: list[FileTouched] = Field(default_factory=list)
    recent_commands: list[CommandItem] = Field(default_factory=list)
    open_items: list[OpenItem] = Field(default_factory=list)
    next_steps: list[NextStep] = Field(default_factory=list)
    sessions_considered: list[str] = Field(default_factory=list)
    redacted_secrets: int = 0
    warnings: list[str] = Field(default_factory=list)
    token_estimate: int = 0
    truncated: bool = False
    degraded: bool = False
    markdown: str | None = None
