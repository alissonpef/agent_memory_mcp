from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from memkeep.models.canonical import Agent, Repo
from memkeep.parsers.antigravity import AntigravityParser
from memkeep.parsers.base import SourceFile
from memkeep.parsers.claude_code import ClaudeCodeParser
from memkeep.parsers.codex import CodexParser
from memkeep.store.db import Database
from memkeep.store.repo import FileMeta, Store
from memkeep.store.usage import UsageQuery, query_usage_report, upsert_token_usage


def _src(path: Path, agent: Agent) -> SourceFile:
    st = path.stat()
    return SourceFile(
        path=path, agent=agent, format="jsonl", size_bytes=st.st_size, mtime_ns=st.st_mtime_ns
    )


def _setup_store(tmp_path: Path) -> tuple[Store, int]:
    store = Store(Database(tmp_path / "u.db"))
    store.upsert_repo(Repo(repo_id="git:app", name="my-app"))
    fid = store.upsert_file(
        FileMeta(
            path=str(tmp_path / "log.jsonl"),
            agent="claude_code",
            fmt="jsonl",
            parser_version="1.1.0",
            size=10,
            mtime_ns=1,
        )
    )
    store.upsert_session(
        {
            "session_id": "claude_code:s1",
            "native_session_id": "s1",
            "agent": "claude_code",
            "started_at": "2026-12-20T12:00:00.000Z",
            "ended_at": "2026-12-20T13:00:00.000Z",
            "repo_id": "git:app",
            "format_version": "claude-jsonl",
            "branch_source": "native",
            "git_branch": "main",
        }
    )
    return store, fid


def test_claude_parser_emits_dedup_key_and_usage(tmp_path: Path) -> None:
    p = tmp_path / "sess-1.jsonl"
    lines = [
        {
            "type": "assistant",
            "uuid": "u1",
            "sessionId": "sess-1",
            "timestamp": "2026-12-20T12:00:00Z",
            "message": {
                "id": "msg_abc",
                "model": "claude-opus-5-5",
                "content": [{"type": "thinking", "thinking": "hmm"}],
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 500,
                    "cache_creation_input_tokens": 50,
                    "output_tokens": 20,
                },
            },
        },
        {
            "type": "assistant",
            "uuid": "u2",
            "sessionId": "sess-1",
            "timestamp": "2026-12-20T12:00:01Z",
            "message": {
                "id": "msg_abc",
                "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": "done"}],
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 500,
                    "cache_creation_input_tokens": 50,
                    "output_tokens": 120,
                },
            },
        },
    ]
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    batches = list(ClaudeCodeParser().parse(_src(p, Agent.CLAUDE_CODE), None))
    usages = [u for b in batches for u in b.token_usage]
    assert len(usages) == 2
    assert usages[0].native_id == usages[1].native_id == "msg-msg_abc"
    assert usages[1].output_tokens == 120
    assert usages[1].model == "claude-opus-5-5"


def test_codex_parser_skips_duplicate_totals_and_separates_cache(tmp_path: Path) -> None:
    p = tmp_path / "rollout-2026-12-20-12345678-1234-1234-1234-1234567890ab.jsonl"
    lines = [
        {
            "type": "session_meta",
            "timestamp": "2026-12-20T12:00:00Z",
            "payload": {"id": "codex-1", "cli_version": "0.120.0", "cwd": "/repo"},
        },
        {
            "type": "turn_context",
            "timestamp": "2026-12-20T12:00:01Z",
            "payload": {"model": "gpt-6.1-sol", "cwd": "/repo"},
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-20T12:00:02Z",
            "ordinal": 2,
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 800,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 100,
                        "reasoning_output_tokens": 40,
                    },
                    "total_token_usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 800,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 100,
                        "reasoning_output_tokens": 40,
                    },
                },
            },
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-20T12:00:03Z",
            "ordinal": 3,
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 800,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 100,
                        "reasoning_output_tokens": 40,
                    },
                    "total_token_usage": {
                        "input_tokens": 1000,
                        "cached_input_tokens": 800,
                        "cache_write_input_tokens": 0,
                        "output_tokens": 100,
                        "reasoning_output_tokens": 40,
                    },
                },
            },
        },
    ]
    p.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    batches = list(CodexParser().parse(_src(p, Agent.CODEX), None))
    usages = [u for b in batches for u in b.token_usage]
    assert len(usages) == 1
    assert usages[0].model == "gpt-6.1-sol"
    assert usages[0].input_tokens == 200
    assert usages[0].cache_read_tokens == 800
    assert usages[0].output_tokens == 100
    assert usages[0].reasoning_tokens == 40


def test_antigravity_parser_emits_usage_and_handles_missing_model(tmp_path: Path) -> None:
    root = tmp_path / "agy"
    tx = root / "brain" / "conv-1" / ".system_generated" / "logs" / "transcript_full.jsonl"
    tx.parent.mkdir(parents=True)
    db = root / "conversation_summaries.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE conversation_summaries "
        "(conversation_id TEXT, title TEXT, workspace_uris TEXT, "
        "parent_conversation_id TEXT, last_modified_time TEXT)"
    )
    con.execute(
        "INSERT INTO conversation_summaries VALUES "
        "('conv-1', 'T', '[]', '', '2026-12-20T12:00:00Z')"
    )
    con.commit()
    con.close()
    lines = [
        {
            "step_index": 0,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-20T12:00:00Z",
            "model": "gemini-helium-medium",
            "input_tokens": 500,
            "output_tokens": 80,
            "cache_read_tokens": 120,
            "content": "hi",
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-20T12:01:00Z",
            "input_tokens": 300,
            "output_tokens": 40,
            "content": "old",
        },
    ]
    tx.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    batches = list(AntigravityParser().parse(_src(tx, Agent.ANTIGRAVITY), None))
    usages = [u for b in batches for u in b.token_usage]
    assert len(usages) == 2
    assert usages[0].model == "gemini-helium-medium"
    assert usages[0].cache_read_tokens == 120
    assert usages[1].model is None


def test_upsert_deduplicates_and_query_aggregates(tmp_path: Path) -> None:
    store, fid = _setup_store(tmp_path)
    recent = (datetime.now(UTC) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    upsert_token_usage(
        store.db,
        [
            {
                "usage_id": "claude_code:s1::msg-1",
                "session_id": "claude_code:s1",
                "agent": "claude_code",
                "model": None,
                "ts": recent,
                "is_sidechain": 0,
                "input_tokens": 100,
                "cache_read_tokens": 50,
                "cache_write_tokens": 10,
                "output_tokens": 20,
                "reasoning_tokens": 0,
                "source_file_id": fid,
                "source_line": 1,
                "source_offset": 0,
            },
            {
                "usage_id": "claude_code:s1::msg-1",
                "session_id": "claude_code:s1",
                "agent": "claude_code",
                "model": "claude-opus-5-5",
                "ts": recent,
                "is_sidechain": 0,
                "input_tokens": 100,
                "cache_read_tokens": 50,
                "cache_write_tokens": 10,
                "output_tokens": 90,
                "reasoning_tokens": 0,
                "source_file_id": fid,
                "source_line": 2,
                "source_offset": 100,
            },
        ],
    )
    for gran in ("hour", "day", "week", "month"):
        rep = query_usage_report(store.db, UsageQuery(granularity=gran))
        assert rep["has_any_data"] is True
        assert rep["totals"]["calls"] == 1
        assert rep["totals"]["output_tokens"] == 90
        assert rep["totals"]["total_tokens"] == 250
        assert rep["by_repo"][0]["repo_name"] == "my-app"
        assert rep["by_model"][0]["model"] == "claude-opus-5-5"
    empty = query_usage_report(store.db, UsageQuery(granularity="day", model="other"))
    assert empty["totals"]["calls"] == 0
    store.db.close()
