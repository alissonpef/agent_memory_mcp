from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from memkeep.parsers.base import SourceFile
from memkeep.parsers.branching import Node, NodeSpec, claude_active, make_node, nodes_from_raw
from memkeep.parsers.claude_code import ClaudeCodeParser
from memkeep.parsers.discovery import discover_claude

CONTRACT = Path(__file__).resolve().parents[1] / "contract" / "claude_code" / "2.1.x"


@dataclass(frozen=True)
class _Meta:
    kind: str = "text"
    api: str | None = None
    tools: tuple[str, ...] = ()
    result_for: str | None = None
    sidechain: bool = False


def _n(
    id: str,
    parent: str | None,
    order: int,
    raw_type: str = "user",
    meta: _Meta | None = None,
) -> Node:
    m = meta or _Meta()
    role = {"user": "user", "assistant": "assistant"}.get(raw_type, "system")
    kind = m.kind
    if m.result_for:
        role, kind = "tool", "tool_result"
    return make_node(
        NodeSpec(
            id=id,
            parent=parent,
            order=order,
            raw_type=raw_type,
            role=role,
            kind=kind,
            api_message_id=m.api,
            tool_call_ids=m.tools,
            tool_result_for=m.result_for,
            is_sidechain=m.sidechain,
        )
    )


def test_parallel_tool_calls_are_not_forks() -> None:
    # one API message split in two lines (two tool_use blocks); each tool_result hangs from
    # its own tool_use line, so a1 and r1 have more than one child: that is not a fork.
    nodes = [
        _n("u1", None, 0),
        # a thinking line of the same API message, sibling of a1 under u1
        _n("a1b", "u1", 1, "assistant", _Meta(kind="thinking", api="msg_1")),
        _n("a1", "u1", 2, "assistant", _Meta(kind="tool_call", api="msg_1", tools=("t1",))),
        _n("a2", "a1", 3, "assistant", _Meta(kind="tool_call", api="msg_1", tools=("t2",))),
        _n("r1", "a1", 4, meta=_Meta(result_for="t1")),
        _n("r2", "a2", 5, meta=_Meta(result_for="t2")),
        _n("a3", "r2", 6, "assistant", _Meta(api="msg_2")),
    ]
    res = claude_active(nodes, None)
    assert res.active_ids == {"u1", "a1", "a2", "r1", "r2", "a3", "a1b"}
    assert res.discarded_ids == set()
    assert res.leaf_id == "a3"
    assert res.method == "claude:last_node"


def _rewind_fixtures() -> list[Path]:
    return sorted(
        p for p in CONTRACT.glob("rewind*.jsonl") if p.with_suffix(".expected.json").is_file()
    )


@pytest.mark.parametrize("fixture", _rewind_fixtures(), ids=lambda p: p.stem)
def test_rewind_branch_discarded(fixture: Path) -> None:
    expected = json.loads(fixture.with_suffix(".expected.json").read_text(encoding="utf-8"))
    st = fixture.stat()
    src = SourceFile(
        path=fixture,
        agent="claude_code",
        format="jsonl",
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
    )
    msgs, leaf = [], None
    for batch in ClaudeCodeParser().parse(src, None):
        msgs += batch.messages
        for c in batch.controls:
            if c.kind == "set_leaf":
                leaf = c.native_id
    assert leaf == expected["last_prompt_leaf"]
    res = claude_active(nodes_from_raw(msgs), leaf)
    assert res.discarded_ids == set(expected["discarded_uuids"])
    assert res.method.startswith("claude:last_prompt")
    assert not (res.active_ids & res.discarded_ids)


def test_rewind_fixture_present() -> None:
    assert _rewind_fixtures(), "at least the provisional rewind fixture must exist"


def test_rewind_simple_tree() -> None:
    # u1 → a1 → u2(abandoned) → a2 ; rewind: u1 → a1 → u3 → a3 (last prompt leaf a3)
    nodes = [
        _n("u1", None, 0),
        _n("a1", "u1", 1, "assistant", _Meta(api="m1")),
        _n("u2", "a1", 2),
        _n("a2", "u2", 3, "assistant", _Meta(api="m2")),
        _n("u3", "a1", 4),
        _n("a3", "u3", 5, "assistant", _Meta(api="m3")),
    ]
    res = claude_active(nodes, "a3")
    assert res.discarded_ids == {"u2", "a2"}
    # without a hint the last conversational node in file order wins
    assert claude_active(nodes, None).discarded_ids == {"u2", "a2"}
    # a leaf hint pointing to the abandoned branch makes it active instead
    assert claude_active(nodes, "a2").discarded_ids == {"u3", "a3"}


def test_stale_leaf_advances_to_latest_descendant() -> None:  # D-003
    nodes = [
        _n("u1", None, 0),
        _n("a1", "u1", 1, "assistant"),
        _n("u2", "a1", 2),
        _n("a2", "u2", 3, "assistant"),
    ]
    res = claude_active(nodes, "a1")
    assert res.leaf_id == "a2"
    assert "stale_leaf" in res.method
    assert res.discarded_ids == set()


def test_compaction_bridge_when_logical_parent_missing() -> None:  # D-002
    nodes = [
        _n("u1", None, 0),
        _n("a1", "u1", 1, "assistant"),
        _n("cb", "gone-uuid", 2, "system/compact_boundary", _Meta(kind="meta")),
        _n("s1", "cb", 3, meta=_Meta(kind="summary")),
        _n("a2", "s1", 4, "assistant"),
    ]
    res = claude_active(nodes, None)
    assert {"u1", "a1", "cb", "s1", "a2"} <= res.active_ids
    assert "compaction_bridge" in res.method


def test_attachment_kept_in_chain_and_meta_not_leaf() -> None:  # D-001, D-004
    nodes = [
        _n("u1", None, 0),
        _n("att", "u1", 1, "attachment", _Meta(kind="meta")),
        _n("a1", "att", 2, "assistant"),
        _n("m1", "a1", 3, meta=_Meta(kind="meta")),  # isMeta user line after the last answer
    ]
    res = claude_active(nodes, None)
    assert res.leaf_id == "a1"
    assert {"u1", "att", "a1"} <= res.active_ids
    assert "att" not in res.discarded_ids  # structural nodes are never "discarded"


def test_sidechain_nodes_ignored_in_main_session() -> None:
    nodes = [
        _n("u1", None, 0),
        _n("a1", "u1", 1, "assistant"),
        _n("s1", "a1", 2, meta=_Meta(sidechain=True)),
    ]
    assert claude_active(nodes, None).leaf_id == "a1"
    assert claude_active(nodes, None, sidechain_session=True).leaf_id == "s1"


def test_orphaned_and_superseded_files_ignored(tmp_path: Path) -> None:
    project = tmp_path / "projects" / "-home-dev-x"
    project.mkdir(parents=True)
    line = json.dumps(
        {
            "type": "user",
            "uuid": "u",
            "sessionId": "s",
            "message": {"role": "user", "content": "hi"},
        }
    )
    for name in ("s.jsonl", "s.orphaned-1700000000.jsonl", "s.jsonl.superseded-1700000000"):
        (project / name).write_text(line + "\n", encoding="utf-8")
    sub = project / "s" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-abc.jsonl").write_text(line + "\n", encoding="utf-8")
    found = {(f.path.name, f.role) for f in discover_claude(tmp_path / "projects")}
    assert found == {
        ("s.jsonl", "main"),
        ("s.orphaned-1700000000.jsonl", "ignored"),
        ("s.jsonl.superseded-1700000000", "ignored"),
        ("agent-abc.jsonl", "subagent"),
    }
    parsed = {s.path.name for s in ClaudeCodeParser().discover([tmp_path / "projects"])}
    assert parsed == {"s.jsonl", "agent-abc.jsonl"}
