from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from memkeep.daemon import Services
from memkeep.paths import discover_agent_roots

CLAUDE_SID = "0b1c2d3e-0000-4000-8000-00000000c1a0"
CODEX_SID = "019b0000-0000-7000-8000-00000000c0de"
GEMINI_SID = "9e000000-0000-4000-8000-00000000ge01"


def _jsonl(path: Path, records: list[dict[str, Any]], mode: str = "w") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r) + "\n")


def _claude(uuid: str, parent: str | None, typ: str, content: Any, **extra: Any) -> dict[str, Any]:
    return {
        "type": typ,
        "uuid": uuid,
        "parentUuid": parent,
        "sessionId": CLAUDE_SID,
        "timestamp": "2026-12-01T10:00:00.000Z",
        "cwd": "/home/dev/work/acme-billing",
        "gitBranch": "main",
        "message": {"role": typ, "content": content, **extra},
    }


def _build_home(home: Path) -> Path:
    claude = home / ".claude" / "projects" / "-home-dev-work-acme-billing" / f"{CLAUDE_SID}.jsonl"
    _jsonl(
        claude,
        [
            _claude("u1", None, "user", "qual banco vetorial usamos?"),
            _claude(
                "a1",
                "u1",
                "assistant",
                [
                    {
                        "type": "tool_use",
                        "id": "toolu_echo",
                        "name": "mcp__memkeep__search_memory",
                        "input": {"query": "banco vetorial"},
                    },
                    {
                        "type": "tool_use",
                        "id": "toolu_bash",
                        "name": "Bash",
                        "input": {"command": "ls docs"},
                    },
                ],
                id="msg_a1",
            ),
            _claude(
                "r2",
                "a1",
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_bash",
                        "content": "adr-vector-store.md",
                    }
                ],
            ),
        ],
    )
    codex = (
        home
        / ".codex"
        / "sessions"
        / "2026"
        / "12"
        / "01"
        / f"rollout-2026-12-01T10-00-00-{CODEX_SID}.jsonl"
    )
    _jsonl(
        codex,
        [
            {
                "timestamp": "2026-12-01T10:00:00.000Z",
                "ordinal": 0,
                "type": "session_meta",
                "payload": {
                    "id": CODEX_SID,
                    "cwd": "/home/dev/work/acme-billing",
                    "cli_version": "0.130.0",
                    "git": {
                        "branch": "main",
                        "repository_url": "https://github.com/acme-org/acme-billing.git",
                    },
                },
            },
            {
                "timestamp": "2026-12-01T10:00:01.000Z",
                "ordinal": 1,
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "retome o handoff"},
            },
            {
                "timestamp": "2026-12-01T10:00:02.000Z",
                "ordinal": 2,
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "name": "mcp__memkeep__get_handoff",
                    "call_id": "call_echo",
                    "arguments": json.dumps({"repo": "acme-billing"}),
                },
            },
            {
                "timestamp": "2026-12-01T10:00:03.000Z",
                "ordinal": 3,
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "call_echo",
                    "output": "# Handoff POISON-ECHO-CODEX decisões vigentes",
                },
            },
        ],
    )
    gemini = home / ".gemini" / "tmp" / ("a" * 64) / "chats" / "session-2026-12-01T10-00-echo.jsonl"
    _jsonl(
        gemini,
        [
            {
                "sessionId": GEMINI_SID,
                "projectHash": "a" * 64,
                "startTime": "2026-12-01T10:00:00.000Z",
                "lastUpdated": "2026-12-01T10:01:00.000Z",
                "directories": ["/home/dev/work/acme-billing"],
            },
            {
                "id": "g1",
                "type": "user",
                "timestamp": "2026-12-01T10:00:00.000Z",
                "content": [{"text": "busque na memória"}],
            },
            {
                "id": "g2",
                "type": "gemini",
                "timestamp": "2026-12-01T10:00:01.000Z",
                "content": [],
                "toolCalls": [
                    {
                        "id": "gc1",
                        "name": "mcp_memkeep_search_memory",
                        "args": {"query": "x"},
                        "status": "success",
                        "result": [
                            {"functionResponse": {"response": {"output": "POISON-ECHO-GEMINI hit"}}}
                        ],
                    }
                ],
            },
        ],
    )
    return claude


def test_memkeep_tool_results_not_indexed(
    tmp_path: Path, services_factory: Callable[..., Services]
) -> None:
    home = tmp_path / "home"
    claude = _build_home(home)
    svc = services_factory()
    roots = discover_agent_roots([home])
    svc.pipeline.ingest_all(roots)
    # the echo result of the Claude call arrives in a later append (another batch / ingest round)
    _jsonl(
        claude,
        [
            _claude(
                "r1",
                "a1",
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_echo",
                        "content": "D-acme-003 POISON-ECHO-CLAUDE sqlite-vec",
                    }
                ],
            ),
            _claude(
                "a2",
                "r1",
                "assistant",
                [{"type": "text", "text": "Usamos sqlite-vec."}],
                id="msg_a2",
            ),
        ],
        mode="a",
    )
    svc.pipeline.ingest_all(roots)
    db = svc.store.db
    assert db.scalar("SELECT COUNT(*) FROM messages WHERE text LIKE '%POISON-ECHO%'") == 0
    assert db.scalar("SELECT COUNT(*) FROM chunks WHERE text LIKE '%POISON-ECHO%'") == 0
    assert db.query("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", ('"POISON"',)) == []
    # memkeep's own tool names never reach the index (user text may say "memória")
    assert (
        db.scalar("SELECT COUNT(*) FROM chunks WHERE text LIKE '%mcp\\_%memkeep%' ESCAPE '\\'") == 0
    )
    assert db.scalar("SELECT COUNT(*) FROM chunks WHERE text LIKE '%search_memory%'") == 0
    echo_results = db.query(
        "SELECT kind, text FROM messages "
        "WHERE tool_result_for IN ('toolu_echo', 'call_echo', 'gc1')"
    )
    assert len(echo_results) == 3
    assert all(r["kind"] == "meta" and r["text"] == "" for r in echo_results)
    codex_call = db.query_one(
        "SELECT kind, tool_calls_json FROM messages WHERE native_id = 'item-2'"
    )
    assert codex_call is not None and codex_call["kind"] == "meta"
    assert json.loads(codex_call["tool_calls_json"])[0]["echo"] is True
    # ordinary tool traffic and text around the echo stay searchable
    indexed = " ".join(r[0] for r in db.query("SELECT text FROM chunks"))
    assert "adr-vector-store.md" in indexed
    assert "Usamos sqlite-vec." in indexed
    assert "tool Bash" in indexed
