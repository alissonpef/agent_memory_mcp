from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from memkeep.parsers.base import ParsedBatch, SourceFile
from memkeep.parsers.gemini_cli import GeminiCliParser, gemini_unchanged

HEADER = {
    "sessionId": "s-1",
    "projectHash": "f" * 64,
    "startTime": "2026-11-01T10:00:00.000Z",
    "lastUpdated": "2026-11-01T10:05:00.000Z",
    "directories": ["/home/dev/work/acme-billing"],
    "kind": "main",
}


def _write(path: Path, records: list[dict[str, Any]]) -> SourceFile:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    st = path.stat()
    return SourceFile(
        path=path,
        agent="gemini_cli",
        format="jsonl",
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
    )


def _parse(src: SourceFile) -> ParsedBatch:
    batches = list(GeminiCliParser().parse(src, None))
    assert len(batches) == 1
    return batches[0]


def _msg(mid: str, typ: str, text: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": mid,
        "type": typ,
        "timestamp": "2026-11-01T10:01:00.000Z",
        "content": [{"text": text}],
        **extra,
    }


def test_rewind_to_record_applied(tmp_path: Path) -> None:
    call = {
        "id": "c1",
        "name": "run_shell_command",
        "args": {"command": "pytest -q"},
        "status": "success",
        "result": [
            {
                "functionResponse": {
                    "id": "c1",
                    "name": "run_shell_command",
                    "response": {"output": "3 passed"},
                }
            }
        ],
    }
    src = _write(
        tmp_path / "session-1.jsonl",
        [
            HEADER,
            _msg("m1", "user", "primeira pergunta"),
            _msg("m2", "gemini", "", toolCalls=[call]),
            _msg("m3", "user", "pergunta abandonada POISON-A"),
            _msg("m4", "gemini", "resposta abandonada POISON-B"),
            {"$rewindTo": "m3"},
            _msg("m5", "user", "pergunta refeita"),
            _msg("m6", "gemini", "resposta final"),
        ],
    )
    b = _parse(src)
    assert b.authoritative and b.full_reparse
    by_id = {m.native_id: m for m in b.messages}
    active = {k for k, m in by_id.items() if m.is_active_branch}
    assert active == {"m1", "m2", "m2#c1", "m5", "m6"}
    assert {k for k, m in by_id.items() if not m.is_active_branch} == {"m3", "m4"}
    assert by_id["m5"].parent_native_id == "m2"
    assert by_id["m6"].parent_native_id == "m5"
    tr = by_id["m2#c1"]
    assert tr.text == "3 passed" and tr.tool_result_for == "c1" and tr.tool_calls[0].exit_code == 0
    assert by_id["m2"].kind == "tool_call"
    sess = b.sessions[0]
    assert sess.native_session_id == "s-1" and sess.cwd == "/home/dev/work/acme-billing"
    assert sess.project_hash == "f" * 64 and sess.branch_source == "unknown"


def test_rewind_to_unknown_id_clears_everything(tmp_path: Path) -> None:
    src = _write(
        tmp_path / "session-2.jsonl",
        [HEADER, _msg("m1", "user", "a"), {"$rewindTo": "nope"}, _msg("m2", "user", "b")],
    )
    by_id = {m.native_id: m.is_active_branch for m in _parse(src).messages}
    assert by_id == {"m1": False, "m2": True}


def test_patch_remove_update_and_order(tmp_path: Path) -> None:
    src = _write(
        tmp_path / "session-3.jsonl",
        [
            HEADER,
            _msg("m1", "user", "a"),
            _msg("m2", "gemini", "b"),
            _msg("m3", "user", "c"),
            {"$patch": {"removeIds": ["m2"]}},
            {"$patch": {"id": "m3", "content": [{"text": "c editado"}]}},
            {"$patch": {"orderIds": ["m1"]}},
        ],
    )
    b = _parse(src)
    by_id = {m.native_id: m for m in b.messages}
    assert not by_id["m2"].is_active_branch
    assert by_id["m3"].text == "c editado"
    # orderIds moves m1 to the end of the active order
    assert by_id["m1"].source_offset > by_id["m3"].source_offset  # type: ignore[operator]


def test_set_messages_replaces_history(tmp_path: Path) -> None:
    src = _write(
        tmp_path / "session-4.jsonl",
        [
            HEADER,
            _msg("m1", "user", "a"),
            {"$set": {"messages": [_msg("m9", "user", "z")], "summary": "Título"}},
        ],
    )
    b = _parse(src)
    assert {m.native_id: m.is_active_branch for m in b.messages} == {"m1": False, "m9": True}
    assert b.sessions[0].title == "Título"


def test_legacy_json_root(tmp_path: Path) -> None:
    path = tmp_path / "session-5.json"
    path.write_text(
        json.dumps(
            {**HEADER, "messages": [_msg("m1", "user", "a"), _msg("m2", "gemini", "b")]}, indent=2
        ),
        encoding="utf-8",
    )
    st = path.stat()
    src = SourceFile(
        path=path, agent="gemini_cli", format="json", size_bytes=st.st_size, mtime_ns=st.st_mtime_ns
    )
    b = _parse(src)
    assert [m.native_id for m in b.messages] == ["m1", "m2"]
    assert b.new_cursor.content_sha256 and b.sessions[0].format_version == "gemini-json-legacy"


def test_unchanged_detection(tmp_path: Path) -> None:
    src = _write(tmp_path / "session-6.jsonl", [HEADER, _msg("m1", "user", "a")])
    cursor = _parse(src).new_cursor
    assert gemini_unchanged(src.path, cursor)
    with src.path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_msg("m2", "gemini", "b")) + "\n")
    assert not gemini_unchanged(src.path, cursor)
    assert not gemini_unchanged(src.path, None)
