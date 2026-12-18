"""Incremental JSONL reader (PRD 5.6 rules)."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from memkeep.parsers.base import IngestCursor
from memkeep.parsers.jsonl_reader import FileBusyError, read_jsonl, with_retry


def _read(path: Path, cursor: IngestCursor | None = None):  # type: ignore[no-untyped-def]
    state, it = read_jsonl(path, cursor)
    lines = list(it)
    return state, lines


def test_partial_line_not_consumed(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    full = b'{"a": 1}\n{"b": 2}\n'
    p.write_bytes(full + b'{"c": 3')  # partial last line, still being written
    state, lines = _read(p)
    assert [ln.obj for ln in lines] == [{"a": 1}, {"b": 2}]
    assert state.new_cursor.committed_offset == len(full)
    assert state.new_cursor.committed_lines == 2
    # the writer finishes the line: only the completed line is read next time
    with p.open("ab") as fh:
        fh.write(b"}\n")
    state2, lines2 = _read(p, state.new_cursor)
    assert state2.full_reparse is False
    assert [ln.obj for ln in lines2] == [{"c": 3}]
    assert lines2[0].line_no == 3
    assert lines2[0].offset == len(full)
    assert state2.new_cursor.committed_offset == p.stat().st_size


def test_truncation_triggers_full_reparse(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": 2}\n{"c": 3}\n')
    state, _ = _read(p)
    p.write_bytes(b'{"x": 1}\n')  # rewritten shorter
    state2, lines2 = _read(p, state.new_cursor)
    assert state2.full_reparse is True
    assert state2.reparse_reason == "truncated"
    assert [ln.obj for ln in lines2] == [{"x": 1}]
    assert state2.new_cursor.committed_offset == p.stat().st_size


def test_head_hash_change_triggers_full_reparse(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": 2}\n')
    state, _ = _read(p)
    # same size or larger, but the beginning was rewritten
    p.write_bytes(b'{"z": 9}\n{"b": 2}\n{"c": 3}\n')
    state2, lines2 = _read(p, state.new_cursor)
    assert state2.full_reparse is True
    assert state2.reparse_reason == "head_changed"
    assert [ln.obj for ln in lines2] == [{"z": 9}, {"b": 2}, {"c": 3}]


def test_tail_hash_change_triggers_full_reparse(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    head = b'{"pad": "' + b"x" * 5000 + b'"}\n'
    p.write_bytes(head + b'{"b": 2}\n')
    state, _ = _read(p)
    p.write_bytes(head + b'{"B": 7}\n{"c": 3}\n')
    state2, _ = _read(p, state.new_cursor)
    assert state2.full_reparse is True
    assert state2.reparse_reason == "tail_changed"


def test_bad_json_and_invalid_utf8_warn_but_advance(tmp_path: Path) -> None:
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"a": 1}\nnot json\n{"t": "caf\xe9"}\n[1, 2]\n\n')
    state, lines = _read(p)
    codes = [w.code for w in state.warnings]
    assert codes == ["bad_json", "utf8_replaced", "not_an_object"]
    assert lines[1].obj is None
    assert lines[2].obj == {"t": "caf\ufffd"}
    assert state.new_cursor.committed_offset == p.stat().st_size
    assert state.new_cursor.committed_lines == 5


def test_large_file_crosses_block_boundaries(tmp_path: Path) -> None:
    p = tmp_path / "big.jsonl"
    rows = [f'{{"i": {i}, "pad": "{"y" * 300}"}}\n'.encode() for i in range(8000)]
    p.write_bytes(b"".join(rows))  # ~2.5 MB > 2 blocks
    state, lines = _read(p)
    assert [ln.obj["i"] for ln in lines if ln.obj] == list(range(8000))
    assert lines[4321].offset == sum(len(r) for r in rows[:4321])
    assert state.new_cursor.committed_offset == p.stat().st_size


def test_busy_file_retries_then_gives_up() -> None:
    calls: list[float] = []
    attempts = {"n": 0}

    def flaky() -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise PermissionError(errno.EACCES, "in use")
        return "ok"

    assert with_retry(flaky, sleep=calls.append) == "ok"
    assert calls == [0.2, 0.4]

    def always_busy() -> str:
        raise OSError(32, "sharing violation")

    calls.clear()
    with pytest.raises(FileBusyError):
        with_retry(always_busy, sleep=calls.append)
    assert calls == [0.2, 0.4, 0.8, 1.6, 3.2]
