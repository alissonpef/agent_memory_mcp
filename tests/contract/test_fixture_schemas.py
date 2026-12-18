"""Phase 0, criterion 5: fixtures follow the expected per-agent schemas (field names only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from memkeep.eval.datasets import SyntheticDataset
from memkeep.models.canonical import Agent
from memkeep.parsers.discovery import discover
from memkeep.parsers.schema_check import (
    SchemaCheckResult,
    check_file,
    check_sqlite,
    load_expected,
)
from memkeep.paths import discover_agent_roots

CONTRACT = Path(__file__).resolve().parent
EXPECTED = CONTRACT / "expected_schemas"

# record types each agent's synthetic sessions must exercise
MUST_COVER: dict[Agent, set[str]] = {
    Agent.CLAUDE_CODE: {
        "user",
        "assistant",
        "system/compact_boundary",
        "last-prompt",
        "ai-title",
        "custom-title",
        "attachment",
    },
    Agent.CODEX: {
        "session_meta",
        "turn_context",
        "response_item/message",
        "response_item/function_call",
        "response_item/function_call_output",
        "response_item/custom_tool_call",
        "response_item/reasoning",
        "event_msg/user_message",
        "event_msg/agent_message",
        "event_msg/thread_rolled_back",
    },
    Agent.GEMINI_CLI: {
        "metadata",
        "message/user",
        "message/gemini",
        "$rewindTo",
        "$patch",
        "$set",
        "<legacy-json-root>",
    },
    Agent.ANTIGRAVITY: {"USER_INPUT", "PLANNER_RESPONSE"},
}


def _check_agent(agent: Agent, homes: Path) -> SchemaCheckResult:
    roots = discover_agent_roots([homes])
    expected = load_expected(agent, EXPECTED)
    result = SchemaCheckResult()
    for f in discover(agent, roots.roots.get(agent, [])):
        label = f.path.relative_to(homes).as_posix()
        if f.format == "sqlite":
            check_sqlite(f.path, expected, result, label)
        elif f.role in ("main", "subagent"):
            check_file(agent, f.path, expected, result, label)
    return result


@pytest.mark.parametrize("agent", list(MUST_COVER), ids=lambda a: a.value)
def test_synthetic_fixtures_match_expected_schema(
    agent: Agent, synthetic_dataset: SyntheticDataset
) -> None:
    result = _check_agent(agent, synthetic_dataset.homes)
    assert result.files > 0
    assert result.invalid_lines == 0
    assert result.problems == []
    missing = MUST_COVER[agent] - set(result.types_seen)
    assert missing == set()


def test_claude_rewind_fixture_matches_expected_schema() -> None:
    fixtures = sorted((CONTRACT / "claude_code" / "2.1.x").glob("*.jsonl"))
    assert fixtures, "no Claude Code contract fixture"
    expected = load_expected(Agent.CLAUDE_CODE, EXPECTED)
    result = SchemaCheckResult()
    for path in fixtures:
        check_file(Agent.CLAUDE_CODE, path, expected, result, path.name)
    assert result.invalid_lines == 0
    assert result.problems == []
    assert {"user", "assistant", "last-prompt"} <= set(result.types_seen)
