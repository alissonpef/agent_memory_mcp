"""File discovery per agent (shared by parsers, `memkeep doctor` and the format inspector)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from memkeep.models.canonical import Agent

_CLAUDE_IGNORED = re.compile(r"\.orphaned-[^/\\]*\.jsonl$|\.jsonl\.superseded-[^/\\]*$")
_GEMINI_TMP = re.compile(r"\.tmp-\d+$|\.tmp$")


@dataclass(frozen=True)
class DiscoveredFile:
    path: Path
    agent: Agent
    format: str  # "jsonl" | "json" | "sqlite"
    role: str  # "main" | "subagent" | "ignored" | "aux"


def is_claude_ignored(path: Path) -> bool:
    """`*.orphaned-*.jsonl` and `*.jsonl.superseded-*` are set-aside transcripts."""
    return bool(_CLAUDE_IGNORED.search(path.name))


def discover_claude(root: Path) -> Iterator[DiscoveredFile]:
    """``<root>`` is ``~/.claude/projects``."""
    if not root.is_dir():
        return
    for project in sorted(p for p in root.iterdir() if p.is_dir()):
        for f in sorted(project.iterdir()):
            if f.is_file() and (f.name.endswith(".jsonl") or ".jsonl.superseded-" in f.name):
                role = "ignored" if is_claude_ignored(f) else "main"
                yield DiscoveredFile(f, Agent.CLAUDE_CODE, "jsonl", role)
        for f in sorted(project.glob("*/subagents/agent-*.jsonl")):
            yield DiscoveredFile(f, Agent.CLAUDE_CODE, "jsonl", "subagent")


def discover_codex(root: Path) -> Iterator[DiscoveredFile]:
    """``<root>`` is ``~/.codex/sessions`` or ``~/.codex/archived_sessions``."""
    if not root.is_dir():
        return
    for f in sorted(root.rglob("rollout-*")):
        if f.is_file() and f.suffix in (".jsonl", ".json"):
            yield DiscoveredFile(f, Agent.CODEX, f.suffix[1:], "main")


def discover_gemini(root: Path) -> Iterator[DiscoveredFile]:
    """``<root>`` is ``~/.gemini/tmp``; sessions live in ``<project>/chats/``."""
    if not root.is_dir():
        return
    for chats in sorted(root.glob("*/chats")):
        for f in sorted(chats.iterdir()):
            if f.is_file() and f.name.startswith("session-") and not _GEMINI_TMP.search(f.name):
                if f.suffix in (".jsonl", ".json"):
                    yield DiscoveredFile(f, Agent.GEMINI_CLI, f.suffix[1:], "main")
            elif f.is_dir():
                for sub in sorted(f.glob("*.jsonl")):
                    yield DiscoveredFile(sub, Agent.GEMINI_CLI, "jsonl", "subagent")


def discover_antigravity(root: Path) -> Iterator[DiscoveredFile]:
    """``<root>`` is ``~/.gemini/antigravity``; one transcript per ``brain/<uuid>``."""
    brain = root / "brain"
    if not brain.is_dir():
        return
    for conv in sorted(p for p in brain.iterdir() if p.is_dir()):
        logs = conv / ".system_generated" / "logs"
        full = logs / "transcript_full.jsonl"
        short = logs / "transcript.jsonl"
        if full.is_file():
            yield DiscoveredFile(full, Agent.ANTIGRAVITY, "jsonl", "main")
        elif short.is_file():
            yield DiscoveredFile(short, Agent.ANTIGRAVITY, "jsonl", "main")
    db = root / "conversation_summaries.db"
    if db.is_file():
        yield DiscoveredFile(db, Agent.ANTIGRAVITY, "sqlite", "aux")


DISCOVERERS = {
    Agent.CLAUDE_CODE: discover_claude,
    Agent.CODEX: discover_codex,
    Agent.GEMINI_CLI: discover_gemini,
    Agent.ANTIGRAVITY: discover_antigravity,
}


def discover(agent: Agent, roots: list[Path]) -> Iterator[DiscoveredFile]:
    fn = DISCOVERERS[agent]
    seen: set[str] = set()
    for root in roots:
        for f in fn(root):
            key = str(f.path.resolve()).casefold()
            if key not in seen:
                seen.add(key)
                yield f
