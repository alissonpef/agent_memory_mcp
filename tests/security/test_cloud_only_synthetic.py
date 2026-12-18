"""The eval runner refuses a cloud provider for anything but the verified synthetic dataset
(PRD 6.3, R4; Phase 2 criterion 7)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from memkeep.config import load_settings
from memkeep.eval.guard import CloudDatasetError, assert_cloud_allowed, is_synthetic_dataset
from memkeep.eval.runner import EvalRunOptions, run_eval
from memkeep.eval.tracking import Tracker

DATASET = Path("datasets/synthetic/v1")


def test_cloud_provider_allowed_on_the_committed_synthetic_dataset() -> None:
    assert is_synthetic_dataset(DATASET)
    assert_cloud_allowed("gemini", DATASET)  # does not raise


def test_local_providers_never_need_the_guard(tmp_path: Path) -> None:
    for provider in ("ollama", "fake"):
        assert_cloud_allowed(provider, tmp_path)  # any directory


def test_cloud_provider_refused_without_a_manifest(tmp_path: Path) -> None:
    (tmp_path / "golden_queries.jsonl").write_text("{}", encoding="utf-8")
    with pytest.raises(CloudDatasetError, match="not the verified synthetic dataset"):
        assert_cloud_allowed("gemini", tmp_path)


def test_cloud_provider_refused_for_a_tampered_dataset(tmp_path: Path) -> None:
    copy = tmp_path / "v1"
    shutil.copytree(DATASET, copy, ignore=shutil.ignore_patterns("homes"))
    manifest = json.loads((copy / "MANIFEST.json").read_text("utf-8"))
    manifest["files"] = {k: v for k, v in manifest["files"].items() if not k.startswith("homes/")}
    (copy / "MANIFEST.json").write_text(json.dumps(manifest), "utf-8")
    assert is_synthetic_dataset(copy)  # intact subset still verifies
    (copy / "golden_queries.jsonl").write_text('{"query": "real private text"}\n', "utf-8")
    assert not is_synthetic_dataset(copy)
    with pytest.raises(CloudDatasetError):
        assert_cloud_allowed("gemini", copy)


def test_cloud_provider_refused_when_an_unlisted_transcript_is_added(tmp_path: Path) -> None:
    """Every listed hash still matches, but one extra session sits under homes/: the corpus
    builder would ingest it, so the guard must refuse the whole directory."""
    copy = tmp_path / "v1"
    shutil.copytree(DATASET, copy)
    assert is_synthetic_dataset(copy)
    extra = copy / "homes" / "claude" / ".claude" / "projects" / "private" / "real.jsonl"
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text('{"type":"user","message":{"content":"real private text"}}\n', "utf-8")
    assert not is_synthetic_dataset(copy)
    with pytest.raises(CloudDatasetError):
        assert_cloud_allowed("gemini", copy)


def test_cloud_provider_refused_when_the_sqlite_fixture_changes(tmp_path: Path) -> None:
    copy = tmp_path / "v1"
    shutil.copytree(DATASET, copy)
    manifest = json.loads((copy / "MANIFEST.json").read_text("utf-8"))
    rel = next(k for k, v in manifest["files"].items() if "logical_sha256" in v)
    con = sqlite3.connect(copy / rel)
    try:
        con.execute("CREATE TABLE planted(x TEXT)")
        con.execute("INSERT INTO planted VALUES ('real private text')")
        con.commit()
    finally:
        con.close()
    assert not is_synthetic_dataset(copy)


def test_cloud_provider_refused_for_an_agent_home(tmp_path: Path) -> None:
    home = tmp_path / ".claude" / "projects"
    home.mkdir(parents=True)
    (home / "session.jsonl").write_text('{"type":"user"}\n', "utf-8")
    with pytest.raises(CloudDatasetError):
        assert_cloud_allowed("gemini", tmp_path)


def test_run_eval_checks_the_guard_before_building_anything(tmp_path: Path) -> None:
    (tmp_path / "golden_queries.jsonl").write_text("", encoding="utf-8")
    scratch = tmp_path / "scratch"
    with pytest.raises(CloudDatasetError):
        run_eval(
            dataset=tmp_path,
            profile="full",
            tracker=Tracker(None),
            settings=load_settings(None, {"data_dir": str(tmp_path / "d")}),
            options=EvalRunOptions(llm_provider="gemini", scratch=scratch),
        )
    assert not scratch.exists()  # nothing was ingested or sent
