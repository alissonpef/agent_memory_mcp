"""Parser registry: one parser per agent; only the enabled sources are returned."""

from __future__ import annotations

from memkeep.config import SourcesConfig
from memkeep.models.canonical import Agent
from memkeep.parsers.base import AgentParser
from memkeep.parsers.claude_code import ClaudeCodeParser
from memkeep.parsers.codex import CodexParser
from memkeep.parsers.gemini_cli import GeminiCliParser


def all_parsers() -> dict[Agent, AgentParser]:
    parsers: dict[Agent, AgentParser] = {
        Agent.CLAUDE_CODE: ClaudeCodeParser(),
        Agent.CODEX: CodexParser(),
        Agent.GEMINI_CLI: GeminiCliParser(),
    }
    try:
        from memkeep.parsers.antigravity import AntigravityParser
    except ImportError:  # pragma: no cover - v1 module
        return parsers
    parsers[Agent.ANTIGRAVITY] = AntigravityParser()
    return parsers


def enabled_parsers(sources: SourcesConfig) -> dict[Agent, AgentParser]:
    flags = {
        Agent.CLAUDE_CODE: sources.claude_code,
        Agent.CODEX: sources.codex,
        Agent.GEMINI_CLI: sources.gemini_cli,
        Agent.ANTIGRAVITY: sources.antigravity,
    }
    return {a: p for a, p in all_parsers().items() if flags.get(a, False)}


def parser_versions() -> dict[str, str]:
    return {a.value: p.parser_version for a, p in all_parsers().items()}
