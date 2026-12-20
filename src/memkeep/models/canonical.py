"""Canonical, agent-independent data model (PRD section 5.5)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field

from memkeep.models.guards import RedactedText


class Agent(StrEnum):
    CLAUDE_CODE = "claude_code"
    CODEX = "codex"
    GEMINI_CLI = "gemini_cli"
    ANTIGRAVITY = "antigravity"
    MANUAL = "manual"


class Role(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class ContentKind(StrEnum):
    TEXT = "text"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    THINKING = "thinking"
    SUMMARY = "summary"
    META = "meta"


BranchSource = Literal["native", "git_head_at_ingest", "unknown"]
ToolKind = Literal["file_edit", "file_read", "shell", "search", "plan", "web", "mcp", "other"]


class ToolCall(BaseModel):
    call_id: str | None = None
    name: str
    canonical_kind: ToolKind = "other"
    args_redacted: dict[str, Any] = Field(default_factory=dict)
    paths: list[str] = Field(default_factory=list)
    command: RedactedText | None = None
    exit_code: int | None = None


class Message(BaseModel):
    message_id: str
    native_id: str
    session_id: str
    parent_id: str | None = None
    agent: Agent
    role: Role
    kind: ContentKind
    ts: AwareDatetime
    text: RedactedText
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_result_for: str | None = None
    is_active_branch: bool = True
    is_sidechain: bool = False
    inherited: bool = False
    model: str | None = None
    cwd: str | None = None
    git_branch: str | None = None
    raw_type: str
    source_file_id: int
    source_line: int | None = None
    source_offset: int | None = None
    redaction_count: int = 0


class Session(BaseModel):
    session_id: str
    native_session_id: str
    agent: Agent
    title: str | None = None
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    cwd: str | None = None
    repo_id: str | None = None
    git_branch: str | None = None
    git_commit: str | None = None
    branch_source: BranchSource = "unknown"
    parent_session_id: str | None = None
    forked_from_session_id: str | None = None
    cli_version: str | None = None
    format_version: str
    status: Literal["live", "closed"] = "live"
    message_count: int = 0
    active_message_count: int = 0
    discarded_message_count: int = 0


class Repo(BaseModel):
    repo_id: str
    name: str
    root_path: str | None = None
    remote_url: str | None = None
    is_confidential: bool = True
    allow_cloud_llm: bool = False


class Chunk(BaseModel):
    chunk_id: str
    session_id: str
    repo_id: str | None
    branch: str | None
    agent: Agent
    ts_start: AwareDatetime
    ts_end: AwareDatetime
    message_ids: list[str]
    text: RedactedText
    ident: str
    title: str | None
    is_active: bool = True
    token_estimate: int


def make_message_id(agent: Agent | str, native_session_id: str, native_id: str) -> str:
    """Stable message id: ``{agent}:{native_session_id}:{native_id}``."""
    return f"{Agent(agent).value}:{native_session_id}:{native_id}"


def make_session_id(agent: Agent | str, native_session_id: str) -> str:
    return f"{Agent(agent).value}:{native_session_id}"
