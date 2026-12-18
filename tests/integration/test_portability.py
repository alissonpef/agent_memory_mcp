"""`memkeep export` and `memkeep backup` over the synthetic dataset."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from memkeep.cli import app
from memkeep.daemon import Services
from memkeep.portability import ExportError, backup_database, export_repo


def _db(svc: Services) -> Path:
    svc.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return svc.data_dir / "memkeep.db"


def test_export_jsonl_has_header_sessions_messages_and_decisions(
    seeded: Services, tmp_path: Path
) -> None:
    out = tmp_path / "acme.jsonl"
    counts = export_repo(_db(seeded), "acme-billing", out)
    records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert records[0]["type"] == "header"
    assert records[0]["format"] == "memkeep-export/1"
    kinds = {r["type"] for r in records}
    assert {"session", "message", "decision"} <= kinds
    assert counts["messages"] == sum(r["type"] == "message" for r in records) > 0
    assert counts["decisions"] >= 2
    assert not list(tmp_path.glob("*.part"))


def test_export_only_contains_the_requested_repo(seeded: Services, tmp_path: Path) -> None:
    out = tmp_path / "acme.jsonl"
    export_repo(_db(seeded), "acme-billing", out)
    repo_ids = {
        r["repo_id"]
        for r in map(json.loads, out.read_text(encoding="utf-8").splitlines())
        if r["type"] == "decision"
    }
    assert len(repo_ids) == 1


def test_export_unknown_repo_fails_without_writing(seeded: Services, tmp_path: Path) -> None:
    out = tmp_path / "x.jsonl"
    with pytest.raises(ExportError):
        export_repo(_db(seeded), "no-such-repo", out)
    assert not out.exists()


def test_export_refuses_to_overwrite(seeded: Services, tmp_path: Path) -> None:
    """Security checklist control 17: export, like backup, never replaces an existing file."""
    out = tmp_path / "acme.jsonl"
    out.write_text("keep me\n", encoding="utf-8")
    with pytest.raises(ExportError, match="already exists"):
        export_repo(_db(seeded), "acme-billing", out)
    assert out.read_text(encoding="utf-8") == "keep me\n"
    assert not list(tmp_path.glob("*.part"))


def test_backup_is_a_consistent_openable_copy(seeded: Services, tmp_path: Path) -> None:
    dest = tmp_path / "bk" / "copy.db"
    backup_database(_db(seeded), dest)
    conn = sqlite3.connect(dest)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    finally:
        conn.close()
    assert n == seeded.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]


def test_backup_refuses_to_overwrite(seeded: Services, tmp_path: Path) -> None:
    dest = tmp_path / "copy.db"
    backup_database(_db(seeded), dest)
    with pytest.raises(ExportError):
        backup_database(_db(seeded), dest)


def test_cli_export_and_backup(seeded: Services, tmp_path: Path) -> None:
    db = _db(seeded)
    runner = CliRunner()
    out = tmp_path / "e.jsonl"
    res = runner.invoke(
        app,
        ["export", "--data-dir", str(db.parent), "--repo", "acme-billing", "--out", str(out)],
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["messages"] > 0
    bk = tmp_path / "b.db"
    res = runner.invoke(app, ["backup", "--data-dir", str(db.parent), "--out", str(bk)])
    assert res.exit_code == 0, res.output
    assert bk.exists()
    res = runner.invoke(app, ["export", "--data-dir", str(db.parent), "--repo", "nope"])
    assert res.exit_code == 2


def test_seed_demo_serves_the_golden_decision_and_is_idempotent(
    synthetic_dataset: object, tmp_path: Path
) -> None:
    from memkeep.backend import LocalBackend
    from memkeep.daemon import build_services
    from memkeep.models.search import SearchMemoryInput

    root = Path(__file__).resolve().parents[2] / "datasets" / "synthetic" / "v1"
    data = tmp_path / "demo"
    runner = CliRunner()
    for _ in range(2):  # second run must not fail on duplicate decisions
        res = runner.invoke(
            app,
            ["seed-demo", "--dataset", str(root), "--data-dir", str(data), "--embedder", "fake"],
        )
        assert res.exit_code == 0, res.output
    from memkeep.config import load_settings

    svc = build_services(load_settings(None, {"data_dir": data, "embedding": {"provider": "fake"}}))
    try:
        out = LocalBackend(svc).search(
            SearchMemoryInput(query="banco vetorial", repo="acme-billing")
        )
        assert out.hits[0].id == "D-acme-003"
    finally:
        svc.close()
