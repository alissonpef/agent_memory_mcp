from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from memkeep.eval.datasets import SyntheticDataset
from memkeep.parsers.base import RawMessage, SourceFile
from memkeep.parsers.branching import TurnItem, codex_rollback
from memkeep.parsers.codex import CodexParser

PARENT_ID = "019a0000-0000-7000-8000-000000000001"
CHILD_ID = "019a0000-0000-7000-8000-000000000002"


def _meta(sid: str, version: str = "0.130.0", **extra: Any) -> dict[str, Any]:
    return {
        "timestamp": "2026-11-01T10:00:00.000Z",
        "ordinal": 0,
        "type": "session_meta",
        "payload": {
            "id": sid,
            "timestamp": "2026-11-01T10:00:00.000Z",
            "cwd": "/home/dev/work/acme-billing",
            "cli_version": version,
            "git": {
                "branch": "main",
                "commit_hash": "c" * 40,
                "repository_url": "git@github.com:acme-org/acme-billing.git",
            },
            **extra,
        },
    }


def _item(ordinal: int, typ: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "timestamp": f"2026-11-01T10:{ordinal:02d}:00.000Z",
        "ordinal": ordinal,
        "type": typ,
        "payload": payload,
    }


def _user(ordinal: int, text: str) -> dict[str, Any]:
    return _item(ordinal, "event_msg", {"type": "user_message", "message": text})


def _assistant(ordinal: int, text: str) -> dict[str, Any]:
    return _item(
        ordinal,
        "response_item",
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": text}],
        },
    )


def _write(path: Path, records: list[dict[str, Any]]) -> SourceFile:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    st = path.stat()
    return SourceFile(
        path=path, agent="codex", format="jsonl", size_bytes=st.st_size, mtime_ns=st.st_mtime_ns
    )


def _messages(src: SourceFile) -> list[RawMessage]:
    return [m for b in CodexParser().parse(src, None) for m in b.messages]


def test_fork_inherited_items_not_duplicated(tmp_path: Path) -> None:
    shared = [_user(1, "pergunta original"), _assistant(2, "resposta original")]
    parent = _write(
        tmp_path / f"rollout-2026-11-01T10-00-00-{PARENT_ID}.jsonl", [_meta(PARENT_ID), *shared]
    )
    child = _write(
        tmp_path / f"rollout-2026-11-01T11-00-00-{CHILD_ID}.jsonl",
        [
            _meta(CHILD_ID, forked_from_id=PARENT_ID, forked_from_ordinal_exclusive=3),
            *shared,
            _user(3, "pergunta nova no fork"),
            _assistant(4, "resposta nova no fork"),
        ],
    )
    parent_msgs = _messages(parent)
    child_msgs = _messages(child)
    assert all(not m.inherited for m in parent_msgs)
    inherited = [m for m in child_msgs if m.inherited]
    own = [m for m in child_msgs if not m.inherited]
    assert [m.text for m in inherited] == [m.text for m in parent_msgs]
    assert [m.text for m in own] == ["pergunta nova no fork", "resposta nova no fork"]
    batches = list(CodexParser().parse(child, None))
    assert batches[0].sessions[0].forked_from_native_session_id == PARENT_ID
    assert batches[0].sessions[0].fork_inherited_before == 3


def test_dataset_forks_inherit_exact_parent_prefix(synthetic_dataset: SyntheticDataset) -> None:
    root = synthetic_dataset.root / "homes" / "codex" / ".codex" / "sessions"
    srcs = {s.path: s for s in CodexParser().discover([root])}
    by_native: dict[str, list[RawMessage]] = {}
    forks: list[tuple[str, int, list[RawMessage]]] = []
    for src in srcs.values():
        batches = list(CodexParser().parse(src, None))
        sess = batches[0].sessions[0]
        msgs = [m for b in batches for m in b.messages]
        by_native[sess.native_session_id] = msgs
        if sess.forked_from_native_session_id:
            forks.append(
                (sess.forked_from_native_session_id, sess.fork_inherited_before or 0, msgs)
            )
    assert len(forks) == 5
    for parent_id, k, msgs in forks:
        parent_texts = [m.text for m in by_native[parent_id] if (m.source_offset or 0) < k]
        assert [m.text for m in msgs if m.inherited] == parent_texts
        assert any(not m.inherited for m in msgs)


def test_user_text_source_depends_on_version(tmp_path: Path) -> None:
    rec = [
        _item(
            1,
            "response_item",
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "via item"}],
            },
        ),
        _user(2, "via event"),
        _item(
            3,
            "response_item",
            {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "<environment_context>x</environment_context>"}
                ],
            },
        ),
    ]
    new = _messages(_write(tmp_path / f"rollout-a-{PARENT_ID}.jsonl", [_meta(PARENT_ID), *rec]))
    old = _messages(
        _write(tmp_path / f"rollout-b-{CHILD_ID}.jsonl", [_meta(CHILD_ID, version="0.110.0"), *rec])
    )
    assert [m.text for m in new if m.role == "user"] == ["via event"]
    assert [(m.text, m.kind) for m in old if m.role == "user"] == [
        ("via item", "text"),
        ("<environment_context>x</environment_context>", "meta"),
    ]


def test_tool_call_and_output_exit_code(tmp_path: Path) -> None:
    rec = [
        _item(
            1,
            "response_item",
            {
                "type": "function_call",
                "name": "shell",
                "call_id": "call_1",
                "arguments": json.dumps({"command": ["bash", "-lc", "pytest -q"]}),
            },
        ),
        _item(
            2,
            "response_item",
            {
                "type": "function_call_output",
                "call_id": "call_1",
                "output": json.dumps({"output": "1 failed", "metadata": {"exit_code": 1}}),
            },
        ),
    ]
    msgs = _messages(_write(tmp_path / f"rollout-c-{PARENT_ID}.jsonl", [_meta(PARENT_ID), *rec]))
    call, out = msgs
    assert call.kind == "tool_call" and call.tool_calls[0].args == {
        "command": ["bash", "-lc", "pytest -q"]
    }
    assert out.kind == "tool_result" and out.text == "1 failed" and out.tool_calls[0].exit_code == 1
    assert out.tool_result_for == "call_1"


def test_rollback_control_and_drop_last_turns(tmp_path: Path) -> None:
    rec = [
        _user(1, "u1"),
        _assistant(2, "a1"),
        _user(3, "u2"),
        _assistant(4, "a2"),
        _item(5, "event_msg", {"type": "thread_rolled_back", "num_turns": 1}),
        _user(6, "u3"),
    ]
    batches = list(
        CodexParser().parse(
            _write(tmp_path / f"rollout-d-{PARENT_ID}.jsonl", [_meta(PARENT_ID), *rec]), None
        )
    )
    controls = [c for b in batches for c in b.controls]
    assert [(c.kind, c.native_id, c.count) for c in controls] == [("rollback_turns", "item-5", 1)]
    items = [
        TurnItem(id=f"item-{i}", order=i, is_user_turn=i in (1, 3, 6)) for i in (1, 2, 3, 4, 6)
    ]
    assert codex_rollback(items, 5, 1) == {"item-3", "item-4"}
    assert codex_rollback(items, 5, 5) == {"item-1", "item-2", "item-3", "item-4"}
    assert codex_rollback(items, 5, 0) == set()
