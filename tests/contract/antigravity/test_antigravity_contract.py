"""Antigravity CLI contract (Phase 2, criterion 1): fixture schema, parser behaviour, ingestion.

The format is undocumented (docs/formats/antigravity.md); these tests pin what the parser relies
on, so a format change fails here first.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from memkeep.daemon import Services
from memkeep.eval.datasets import SyntheticDataset
from memkeep.models.canonical import Agent, ContentKind, Role
from memkeep.parsers.antigravity import (
    FORMAT,
    AntigravityParser,
    read_summary,
    summaries_db_for,
    uri_to_path,
)
from memkeep.parsers.base import ParsedBatch, SourceFile
from memkeep.parsers.schema_check import SchemaCheckResult, check_file, check_sqlite, load_expected
from memkeep.parsers.tool_mapping import canonical_kind
from memkeep.paths import discover_agent_roots

EXPECTED = Path(__file__).resolve().parents[1] / "expected_schemas"
CONV = "6f1c0a52-0000-4000-8000-00000000c0de"


def _parse(path: Path) -> ParsedBatch:
    parser = AntigravityParser()
    st = path.stat()
    src = SourceFile(
        path=path,
        agent=Agent.ANTIGRAVITY,
        format="jsonl",
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
    )
    batches = list(parser.parse(src, None))
    assert len(batches) == 1
    return batches[0]


def _write_conv(
    root: Path,
    lines: list[dict[str, Any]],
    *,
    conv: str = CONV,
    summary: dict[str, Any] | None = None,
    with_db: bool = True,
) -> Path:
    """A minimal ``~/.gemini/antigravity`` tree (synthetic) with one conversation."""
    logs = root / "brain" / conv / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / "transcript_full.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    if with_db:
        db = sqlite3.connect(root / "conversation_summaries.db")
        db.execute(
            "CREATE TABLE IF NOT EXISTS conversation_summaries (conversation_id TEXT PRIMARY KEY,"
            " title TEXT, workspace_uris TEXT, parent_conversation_id TEXT, nesting_depth INTEGER,"
            " last_modified_time TEXT, project_id TEXT, agent_name TEXT)"
        )
        row = {
            "conversation_id": conv,
            "title": "demo: synthetic",
            "workspace_uris": json.dumps(["file:///home/dev/work/demo"]),
            "parent_conversation_id": None,
            "last_modified_time": "2026-11-20T10:00:00.000Z",
            **(summary or {}),
        }
        db.execute(
            "INSERT OR REPLACE INTO conversation_summaries (conversation_id, title,"
            " workspace_uris, parent_conversation_id, last_modified_time)"
            " VALUES (:conversation_id, :title, :workspace_uris, :parent_conversation_id,"
            " :last_modified_time)",
            row,
        )
        db.commit()
        db.close()
    return path


def _step(i: int, t: str, **kw: Any) -> dict[str, Any]:
    source = {"USER_INPUT": "USER_EXPLICIT", "PLANNER_RESPONSE": "MODEL"}.get(t, "SYSTEM")
    return {
        "type": t,
        "source": source,
        "step_index": i,
        "created_at": f"2026-11-20T09:{i:02d}:00.000Z",
        "status": "DONE",
        **kw,
    }


# ------------------------------------------------------------------ fixture schema


def test_synthetic_antigravity_matches_expected_schema(synthetic_dataset: SyntheticDataset) -> None:
    roots = discover_agent_roots([synthetic_dataset.homes]).roots[Agent.ANTIGRAVITY]
    expected = load_expected(Agent.ANTIGRAVITY, EXPECTED)
    result = SchemaCheckResult()
    parser = AntigravityParser()
    transcripts = list(parser.discover(roots))
    assert len(transcripts) == 30
    for src in transcripts:
        check_file(Agent.ANTIGRAVITY, src.path, expected, result, src.path.name)
        assert parser.sniff(src.path.read_bytes()[:4096]) == FORMAT
    db = summaries_db_for(transcripts[0].path)
    check_sqlite(db, expected, result, db.name)
    assert result.invalid_lines == 0
    assert result.problems == []
    assert {"USER_INPUT", "PLANNER_RESPONSE", "GENERIC", "EPHEMERAL_MESSAGE"} <= set(
        result.types_seen
    )


# ------------------------------------------------------------------ parser


def test_parser_pairs_tool_results_fifo_and_reads_summary(
    synthetic_dataset: SyntheticDataset,
) -> None:
    roots = discover_agent_roots([synthetic_dataset.homes]).roots[Agent.ANTIGRAVITY]
    for src in AntigravityParser().discover(roots):
        b = _parse(src.path)
        (sess,) = b.sessions
        assert sess.native_session_id == src.path.parents[2].name
        assert sess.cwd and sess.cwd.endswith(sess.title.split(":", 1)[0])  # repo from workspace
        assert sess.branch_source == "unknown" and sess.git_branch is None
        assert b.authoritative and b.full_reparse and not b.warnings
        calls = {c.call_id: c for m in b.messages for c in m.tool_calls if m.role == Role.ASSISTANT}
        results = [m for m in b.messages if m.kind == ContentKind.TOOL_RESULT]
        assert len(results) == len(calls) > 0  # one GENERIC per call in the synthetic data
        for r in results:
            call = calls[r.tool_result_for]
            assert r.parent_native_id == call.call_id.split("#")[0]
            assert call.result == r.text
        ids = [m.native_id for m in b.messages]
        assert len(ids) == len(set(ids))
        assert all(i.startswith("step-") for i in ids)


def test_parser_edge_cases(tmp_path: Path) -> None:
    path = _write_conv(
        tmp_path,
        [
            _step(0, "USER_INPUT", content="rode os testes"),
            _step(1, "PLANNER_RESPONSE", content="", thinking="pensando", model="m"),
            _step(
                2,
                "PLANNER_RESPONSE",
                content="",
                tool_calls=[
                    {"name": "run_command", "args": {"CommandLine": "pytest"}},
                    {"name": "view_file", "args": {"AbsolutePath": "a.py"}},
                ],
            ),
            _step(3, "GENERIC", content="1 failed", exit_code=1),
            _step(4, "GENERIC", content="conteudo de a.py", error="boom"),
            _step(5, "GENERIC", content="sobrou"),
            _step(6, "ERROR_MESSAGE", content="erro"),
            _step(7, "CHECKPOINT"),
            _step(8, "FUTURE_TYPE", content="?"),
            {"type": "GENERIC", "source": "SYSTEM", "created_at": "2026-11-20T09:09:00Z"},
        ],
        summary={
            "workspace_uris": json.dumps(["file:///C:/Users/dev/My%20Repo", "file:///other"]),
            "parent_conversation_id": "parent-conv",
        },
    )
    b = _parse(path)
    by_id = {m.native_id: m for m in b.messages}
    assert by_id["step-1"].kind == ContentKind.THINKING and by_id["step-1"].text == "pensando"
    assert by_id["step-2"].kind == ContentKind.TOOL_CALL
    r3, r4 = by_id["step-3"], by_id["step-4"]
    assert (r3.tool_result_for, r3.tool_calls[0].exit_code) == ("step-2#0", 1)
    assert (r4.tool_result_for, r4.tool_calls[0].exit_code) == ("step-2#1", 1)
    assert by_id["step-5"].kind == ContentKind.META  # GENERIC without a pending call
    for k in ("step-6", "step-7", "step-8"):
        assert by_id[k].kind == ContentKind.META and by_id[k].role == Role.SYSTEM
    codes = sorted(w.code for w in b.warnings)
    assert codes == ["no_step_index", "unknown_type"]
    (sess,) = b.sessions
    assert sess.cwd == "C:/Users/dev/My Repo"
    assert sess.parent_native_session_id == "parent-conv" and sess.is_sidechain
    assert sess.ended_at is not None and sess.ended_at.isoformat().startswith("2026-11-20T10:00")


def test_missing_summary_db_still_parses_with_warning(tmp_path: Path) -> None:
    path = _write_conv(tmp_path, [_step(0, "USER_INPUT", content="oi")], with_db=False)
    b = _parse(path)
    assert [w.code for w in b.warnings] == ["no_summary"]
    assert b.sessions[0].cwd is None and len(b.messages) == 1
    assert read_summary(tmp_path / "missing.db", CONV) is None


def test_summary_db_is_opened_read_only(tmp_path: Path) -> None:
    path = _write_conv(tmp_path, [_step(0, "USER_INPUT", content="oi")])
    db = summaries_db_for(path)
    before = db.read_bytes()
    _parse(path)
    assert db.read_bytes() == before
    assert not (db.parent / (db.name + "-wal")).exists()


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("file:///home/dev/work/x", "/home/dev/work/x"),
        ("file:///C:/Users/Dev/My%20Repo", "C:/Users/Dev/My Repo"),
        ("file://server/share/repo", "//server/share/repo"),
        ("file://localhost/srv/r", "/srv/r"),
        ("C:\\plain\\path", "C:\\plain\\path"),
    ],
)
def test_workspace_uri_to_path(uri: str, expected: str) -> None:
    assert uri_to_path(uri) == expected


def test_tool_names_map_to_canonical_kinds() -> None:
    kinds = {
        n: canonical_kind(Agent.ANTIGRAVITY, n)
        for n in (
            "run_command",
            "edit_file",
            "view_file",
            "update_steps",
            "mcp_memkeep_get_handoff",
        )
    }
    assert kinds == {
        "run_command": "shell",
        "edit_file": "file_edit",
        "view_file": "file_read",
        "update_steps": "plan",
        "mcp_memkeep_get_handoff": "mcp",
    }


# ------------------------------------------------------------------ ingestion


def test_ingest_with_antigravity_has_150_main_sessions(
    synthetic_homes: Path, services_factory: Callable[..., Services]
) -> None:
    svc = services_factory()  # on by default since D-031
    assert svc.settings.sources.antigravity is True
    stats = svc.pipeline.ingest_all(discover_agent_roots([synthetic_homes]), full=True)
    assert stats.files_error == 0, stats.errors
    counts = svc.store.counts()
    assert counts["sessions_main"] == 150
    rows = svc.db.query(
        """SELECT r.name, COUNT(*) FROM sessions s JOIN repos r ON r.repo_id = s.repo_id
           WHERE s.agent = 'antigravity' GROUP BY r.name"""
    )
    assert {r[0]: r[1] for r in rows} == {
        n: 5
        for n in (
            "acme-billing",
            "ledger-cli",
            "nimbus-infra",
            "orbit-mobile",
            "pixel-web",
            "sigma-ml",
        )
    }
    # the MVP scope (Antigravity off) still sees 120
    off = services_factory("off", sources={"antigravity": False})
    off.pipeline.ingest_all(discover_agent_roots([synthetic_homes]), full=True)
    assert off.store.counts()["sessions_main"] == 120


def test_memkeep_calls_are_not_indexed(
    tmp_path: Path, services_factory: Callable[..., Services]
) -> None:
    root = tmp_path / "home" / ".gemini" / "antigravity"
    _write_conv(
        root,
        [
            _step(0, "USER_INPUT", content="qual o handoff?"),
            _step(
                1,
                "PLANNER_RESPONSE",
                content="",
                tool_calls=[{"name": "mcp_memkeep_get_handoff", "args": {"repo": "demo"}}],
            ),
            _step(2, "GENERIC", content="# Handoff — ECHO-TOKEN-7731"),
            _step(3, "PLANNER_RESPONSE", content="feito"),
        ],
    )
    svc = services_factory(sources={"antigravity": True})
    stats = svc.pipeline.ingest_all(discover_agent_roots([tmp_path / "home"]), full=True)
    assert stats.files_error == 0
    kinds = dict(
        svc.db.query(
            "SELECT native_id, kind FROM messages WHERE session_id = ?", (f"antigravity:{CONV}",)
        )
    )
    assert kinds["step-1"] == "meta" and kinds["step-2"] == "meta"
    assert not svc.db.query("SELECT 1 FROM messages WHERE text LIKE '%ECHO-TOKEN%'")
    assert not svc.db.query("SELECT 1 FROM chunks WHERE text LIKE '%ECHO-TOKEN%'")
