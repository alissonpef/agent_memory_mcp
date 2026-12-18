"""Random corruption of real (synthetic) transcripts must never crash a parser.

Deterministic: ``derandomize=True`` makes Hypothesis derive its examples from the test itself.
"""

from __future__ import annotations

import json
import tempfile
from functools import cache
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from memkeep.parsers.base import IngestCursor, SourceFile
from memkeep.parsers.claude_code import ClaudeCodeParser
from memkeep.parsers.codex import CodexParser
from memkeep.parsers.gemini_cli import GeminiCliParser

DATASET = Path(__file__).resolve().parents[2] / "datasets" / "synthetic" / "v1" / "homes"
UUID = "0f0f0f0f-1111-4222-8333-444444444444"

KEYS = [
    "type",
    "uuid",
    "parentUuid",
    "logicalParentUuid",
    "sessionId",
    "message",
    "content",
    "role",
    "id",
    "isMeta",
    "isSidechain",
    "isCompactSummary",
    "subtype",
    "leafUuid",
    "timestamp",
    "cwd",
    "gitBranch",
    "toolUseResult",
    "forkedFrom",
    "payload",
    "ordinal",
    "call_id",
    "arguments",
    "output",
    "num_turns",
    "name",
    "input",
    "summary",
    "$rewindTo",
    "$patch",
    "$set",
    "removeIds",
    "orderIds",
    "updates",
    "toolCalls",
    "result",
    "status",
    "projectHash",
    "directories",
    "messages",
    "text",
    "tool_use_id",
    "is_error",
    "functionResponse",
    "response",
    "model",
    "cli_version",
    "forked_from_id",
    "forked_from_ordinal_exclusive",
    "git",
    "repository_url",
]
TYPES = [
    "user",
    "assistant",
    "system",
    "attachment",
    "last-prompt",
    "ai-title",
    "custom-title",
    "session_meta",
    "turn_context",
    "response_item",
    "event_msg",
    "compacted",
    "message",
    "function_call",
    "function_call_output",
    "thread_rolled_back",
    "user_message",
    "reasoning",
    "gemini",
    "info",
    "tool_use",
    "tool_result",
    "text",
    "thinking",
    "compact_boundary",
]

json_leaf = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(-5, 10**12),
    st.floats(allow_nan=True),
    st.sampled_from(TYPES),
    st.text(max_size=12),
    st.sampled_from(["u1", "a1", UUID, "item-3", "c1"]),
)
json_value = st.recursive(
    json_leaf,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4),
        st.dictionaries(st.sampled_from(KEYS), inner, max_size=5),
    ),
    max_leaves=12,
)
json_record = st.dictionaries(st.sampled_from(KEYS), json_value, max_size=8)


@cache
def _seed_lines(agent: str) -> list[bytes]:
    pattern = {
        "claude": "claude/.claude/projects/*/*.jsonl",
        "codex": "codex/.codex/sessions/**/rollout-*.jsonl",
        "gemini": "gemini/.gemini/tmp/*/chats/session-*.jsonl",
        "gemini_json": "gemini/.gemini/tmp/*/chats/session-*.json",
    }[agent]
    files = sorted(DATASET.glob(pattern))[:3]
    lines: list[bytes] = []
    for f in files:
        lines += f.read_bytes().splitlines(keepends=True)[:40]
    return lines


mutation = st.one_of(
    st.tuples(st.just("truncate"), st.integers(0, 10**6)),
    st.tuples(st.just("flip"), st.integers(0, 10**6), st.integers(0, 255)),
    st.tuples(st.just("delete"), st.integers(0, 10**4)),
    st.tuples(st.just("duplicate"), st.integers(0, 10**4)),
    st.tuples(st.just("garbage"), st.integers(0, 10**4), st.binary(max_size=40)),
    st.tuples(st.just("record"), st.integers(0, 10**4), json_record),
    st.tuples(st.just("rewrite"), st.integers(0, 10**4), st.sampled_from(KEYS), json_value),
)


def _apply_rewrite(lines: list[bytes], idx: int, op: tuple[Any, ...]) -> list[bytes]:
    try:
        obj = json.loads(lines[idx])
    except ValueError:
        return lines
    if not isinstance(obj, dict):
        return lines
    target = (
        obj.get("payload") if isinstance(obj.get("payload"), dict) and op[2] != "payload" else obj
    )
    target[op[2]] = op[3]
    return [*lines[:idx], json.dumps(obj, default=str).encode() + b"\n", *lines[idx + 1 :]]


def _apply_byte_mutation(lines: list[bytes], kind: str, op: tuple[Any, ...]) -> list[bytes]:
    data = bytearray(b"".join(lines))
    if kind == "truncate":
        return [bytes(data[: op[1] % (len(data) + 1)])]
    if data:
        data[op[1] % len(data)] = op[2]
    return [bytes(data)]


def _apply(lines: list[bytes], op: tuple[Any, ...]) -> list[bytes]:
    kind = op[0]
    if not lines and kind not in ("garbage", "record"):
        return lines
    if kind in ("truncate", "flip"):
        return _apply_byte_mutation(lines, kind, op)
    i = op[1] % max(len(lines), 1)
    if kind == "delete":
        result = lines[:i] + lines[i + 1 :]
    elif kind == "duplicate":
        result = lines[: i + 1] + lines[i:]
    elif kind == "garbage":
        result = [*lines[:i], op[2] + b"\n", *lines[i:]]
    elif kind == "record":
        result = [*lines[:i], json.dumps(op[2], default=str).encode() + b"\n", *lines[i:]]
    else:
        result = _apply_rewrite(lines, i, op)
    return result


PARSERS = {
    "claude": (ClaudeCodeParser(), f"{UUID}.jsonl", "jsonl", "claude_code"),
    "codex": (CodexParser(), f"rollout-2026-12-01T10-00-00-{UUID}.jsonl", "jsonl", "codex"),
    "gemini": (GeminiCliParser(), "session-2026-12-01T10-00-fuzz.jsonl", "jsonl", "gemini_cli"),
    "gemini_json": (GeminiCliParser(), "session-2026-12-01T10-00-fuzz.json", "json", "gemini_cli"),
}


def _parse_all(agent: str, path: Path, cursor: IngestCursor | None) -> IngestCursor | None:
    parser, _, fmt, agent_name = PARSERS[agent]
    st_ = path.stat()
    src = SourceFile(
        path=path, agent=agent_name, format=fmt, size_bytes=st_.st_size, mtime_ns=st_.st_mtime_ns
    )
    last = None
    for batch in parser.parse(src, cursor):
        for m in batch.messages:
            assert isinstance(m.text, str)
        last = batch.new_cursor
    return last


@settings(
    max_examples=1000,
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(
    agent=st.sampled_from(sorted(PARSERS)),
    ops=st.lists(mutation, min_size=1, max_size=4),
    append=st.lists(json_record, max_size=2),
)
def test_random_corruption_never_crashes(
    agent: str, ops: list[tuple[Any, ...]], append: list[dict[str, Any]]
) -> None:
    lines = list(_seed_lines(agent))
    for op in ops:
        lines = _apply(lines, op)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / PARSERS[agent][1]
        path.write_bytes(b"".join(lines))
        cursor = _parse_all(agent, path, None)
        if append:
            with path.open("ab") as fh:
                for rec in append:
                    fh.write(json.dumps(rec, default=str).encode() + b"\n")
            _parse_all(agent, path, cursor)
