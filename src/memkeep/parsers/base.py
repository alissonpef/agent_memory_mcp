"""Parser interface (PRD section 5.6) and the raw records parsers hand to the pipeline.

Parsers never redact. They produce ``RawMessage`` objects with the original text; the ingest
pipeline redacts every string and only then builds the canonical ``Message`` (whose ``text`` is
a ``RedactedText``). Raw text lives only in memory during one pipeline batch.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from memkeep.models.canonical import Agent, BranchSource, ContentKind, Role

FileFormat = Literal["jsonl", "json", "sqlite"]


class SourceFile(BaseModel):
    path: Path
    agent: Agent
    format: FileFormat
    size_bytes: int
    mtime_ns: int
    role: Literal["main", "subagent", "aux"] = "main"


class IngestCursor(BaseModel):
    committed_offset: int = 0
    committed_lines: int = 0
    head_sha256: str | None = None
    tail_sha256: str | None = None
    parser_version: str | None = None
    content_sha256: str | None = None


class ParseWarning(BaseModel):
    line: int | None = None
    offset: int | None = None
    code: str
    detail: str = ""  # never raw content


@dataclass
class RawToolCall:
    name: str
    call_id: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    result: str | None = None
    exit_code: int | None = None


@dataclass
class RawMessage:
    """One canonical message before redaction."""

    native_id: str
    session_native_id: str
    role: Role
    kind: ContentKind
    ts: datetime
    text: str
    raw_type: str
    parent_native_id: str | None = None
    tool_calls: list[RawToolCall] = field(default_factory=list)
    tool_result_for: str | None = None
    api_message_id: str | None = None
    is_sidechain: bool = False
    inherited: bool = False
    is_active_branch: bool = True
    model: str | None = None
    cwd: str | None = None
    git_branch: str | None = None
    source_line: int | None = None
    source_offset: int | None = None
    structural: bool = False  # graph-only node (e.g. Claude attachment): stored as META, empty


@dataclass
class RawSession:
    native_session_id: str
    agent: Agent
    format_version: str
    started_at: datetime | None = None
    ended_at: datetime | None = None
    title: str | None = None
    cwd: str | None = None
    git_branch: str | None = None
    git_commit: str | None = None
    git_remote: str | None = None
    branch_source: BranchSource = "unknown"
    parent_native_session_id: str | None = None
    forked_from_native_session_id: str | None = None
    cli_version: str | None = None
    is_sidechain: bool = False
    leaf_native_id: str | None = None
    # Codex fork: items with ordinal < K were copied from the parent rollout
    fork_inherited_before: int | None = None
    # Gemini: sha256 of the project root path (maps the session to a repo alias)
    project_hash: str | None = None


@dataclass
class BranchControl:
    """A control record that changes the active branch of already-stored messages."""

    kind: Literal["rewind_to", "remove_ids", "rollback_turns", "set_leaf", "replace_all"]
    native_id: str | None = None
    ids: list[str] = field(default_factory=list)
    count: int = 0


@dataclass
class RawTokenUsage:
    """One model-call token usage event reported by an agent log."""

    native_id: str
    session_native_id: str
    ts: datetime
    model: str | None = None
    is_sidechain: bool = False
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    source_line: int | None = None
    source_offset: int | None = None


@dataclass
class ParsedBatch:
    sessions: list[RawSession]
    messages: list[RawMessage]
    new_cursor: IngestCursor
    full_reparse: bool
    token_usage: list[RawTokenUsage] = field(default_factory=list)
    controls: list[BranchControl] = field(default_factory=list)
    warnings: list[ParseWarning] = field(default_factory=list)
    bytes_read: int = 0
    # only the last batch of a file carries the final cursor
    final: bool = True
    # the parser replays the whole file every time (small formats): messages of the session
    # that are absent from ``messages`` no longer exist and must be marked discarded
    authoritative: bool = False


class ActiveBranchResult(BaseModel):
    active_ids: set[str] = Field(default_factory=set)
    discarded_ids: set[str] = Field(default_factory=set)
    leaf_id: str | None = None
    method: str


class AgentParser(Protocol):
    agent: Agent
    parser_version: str

    def discover(self, roots: list[Path]) -> Iterable[SourceFile]: ...

    def sniff(self, head: bytes) -> str | None: ...

    def parse(self, src: SourceFile, cursor: IngestCursor | None) -> Iterable[ParsedBatch]: ...


def as_dict(value: object) -> dict[str, Any]:
    """``value`` if it is a JSON object, else ``{}`` (typed narrowing for parser code)."""
    return value if isinstance(value, dict) else {}


def as_str(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def non_neg_int(value: object) -> int:
    """Integer >= 0 (booleans rejected), else ``0``."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
