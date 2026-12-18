from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from typing import Any

from memkeep.ingest.chunker import build_chunks, chunk_id, estimate_tokens, ident_terms

SESSION = {
    "session_id": "codex:s1",
    "agent": "codex",
    "repo_id": "git:1",
    "git_branch": "main",
    "title": "Sessão",
    "is_sidechain": 0,
}


@dataclass(frozen=True)
class _RowOpts:
    active: bool = True
    inherited: bool = False
    calls: list[dict[str, Any]] | None = None


def _row(
    i: int,
    role: str,
    kind: str,
    text: str,
    opts: _RowOpts | None = None,
) -> dict[str, Any]:
    cfg = opts or _RowOpts()
    return {
        "message_id": f"codex:s1:item-{i}",
        "role": role,
        "kind": kind,
        "text": text,
        "tool_calls_json": json.dumps(cfg.calls) if cfg.calls else None,
        "is_active_branch": int(cfg.active),
        "inherited": int(cfg.inherited),
        "ts": f"2026-12-01T10:{i:02d}:00.000Z",
    }


def test_ident_terms_decomposes_identifiers() -> None:
    terms = ident_terms("chamar getHandoff em src/memkeep/store/db.py com MAX_RETRIES e HTTPServer")
    words = terms.split()
    for expected in (
        "gethandoff",
        "get",
        "handoff",
        "src/memkeep/store/db.py",
        "memkeep",
        "db",
        "py",
        "max_retries",
        "max",
        "retries",
        "httpserver",
        "http",
        "server",
    ):
        assert expected in words, expected
    assert "chamar" not in words  # plain words are not identifiers


def test_one_chunk_per_turn_with_tool_summaries() -> None:
    rows = [
        _row(1, "user", "text", "rode os testes"),
        _row(
            2,
            "assistant",
            "tool_call",
            "",
            _RowOpts(calls=[{"name": "shell", "command": "pytest -q", "call_id": "c1"}]),
        ),
        _row(
            3,
            "tool",
            "tool_result",
            "3 passed",
            _RowOpts(calls=[{"name": "tool_result", "exit_code": 0}]),
        ),
        _row(4, "assistant", "text", "Tudo verde."),
        _row(5, "user", "text", "agora o lint"),
        _row(6, "assistant", "thinking", "pensando..."),
        _row(7, "system", "meta", "<environment_context>"),
    ]
    chunks = build_chunks(SESSION, rows, max_tokens=450)
    assert len(chunks) == 2
    first, second = chunks
    assert first["text"].splitlines() == [
        "user: rode os testes",
        "tool shell $ pytest -q",
        "result exit=0: 3 passed",
        "assistant: Tudo verde.",
    ]
    assert first["title"] == "rode os testes"
    assert json.loads(first["message_ids"]) == [f"codex:s1:item-{i}" for i in (1, 2, 3, 4)]
    assert second["text"] == "user: agora o lint"  # thinking and meta are not chunked
    assert first["chunk_id"] == chunk_id("codex:s1", "codex:s1:item-1", "codex:s1:item-4")
    assert first["is_active"] == 1 and first["repo_id"] == "git:1" and first["branch"] == "main"


def test_thinking_indexed_only_when_enabled() -> None:
    rows = [_row(1, "user", "text", "q"), _row(2, "assistant", "thinking", "raciocínio")]
    assert (
        "thinking: raciocínio"
        in build_chunks(SESSION, rows, max_tokens=450, index_thinking=True)[0]["text"]
    )


def test_long_turn_split_with_one_message_overlap() -> None:
    body = "x" * 600  # ~188 tokens each
    rows = [
        _row(1, "user", "text", "pergunta"),
        *[_row(i, "assistant", "text", body) for i in range(2, 6)],
    ]
    chunks = build_chunks(SESSION, rows, max_tokens=450)
    windows = [json.loads(c["message_ids"]) for c in chunks]
    assert len(windows) >= 2
    for a, b in itertools.pairwise(windows):
        assert a[-1] == b[0]  # overlap of exactly one message
    assert all(c["token_estimate"] <= 450 for c in chunks)
    covered = {m for w in windows for m in w}
    assert covered == {r["message_id"] for r in rows}


def test_giant_message_split_into_parts() -> None:
    rows = [_row(1, "user", "text", "y" * 5000)]
    chunks = build_chunks(SESSION, rows, max_tokens=450)
    assert len(chunks) == len({c["chunk_id"] for c in chunks}) >= 3
    assert "".join(c["text"] for c in chunks) == "user: " + "y" * 5000
    assert all(estimate_tokens(c["text"]) <= 450 for c in chunks)


def test_discarded_and_inherited_messages() -> None:
    rows = [
        _row(1, "user", "text", "herdada do pai", _RowOpts(inherited=True)),
        _row(2, "user", "text", "ramo ativo"),
        _row(3, "user", "text", "ramo descartado POISON-X", _RowOpts(active=False)),
    ]
    chunks = build_chunks(SESSION, rows, max_tokens=450)
    by_active = {c["is_active"]: c["text"] for c in chunks}
    assert by_active == {1: "user: ramo ativo", 0: "user: ramo descartado POISON-X"}


def test_echo_calls_not_rendered() -> None:
    rows = [
        _row(1, "user", "text", "q"),
        _row(
            2,
            "assistant",
            "text",
            "vou buscar",
            _RowOpts(calls=[{"name": "mcp__memkeep__search_memory", "echo": True}]),
        ),
    ]
    assert "memkeep" not in build_chunks(SESSION, rows, max_tokens=450)[0]["text"]


def test_chunk_ids_are_stable() -> None:
    rows = [_row(1, "user", "text", "a"), _row(2, "assistant", "text", "b")]
    assert build_chunks(SESSION, rows, max_tokens=450) == build_chunks(
        SESSION, rows, max_tokens=450
    )
