"""Nothing planted reaches the disk: SQLite (main file, WAL, SHM), the Chroma directory and the
logs are scanned for every planted value and its base64 forms (RNF-07, criterion 3)."""

from __future__ import annotations

import base64
import logging
from pathlib import Path

from memkeep.backend import LocalBackend
from memkeep.config import load_settings
from memkeep.daemon import build_services
from memkeep.embed.fake import HashEmbedder
from memkeep.eval.datasets import SyntheticDataset, all_sensitive_values
from memkeep.models.handoff import HandoffInput
from memkeep.models.search import SearchMemoryInput
from memkeep.paths import discover_agent_roots


def _needles(value: str) -> set[bytes]:
    raw = value.encode("utf-8")
    out = {raw}
    for enc in (base64.b64encode(raw), base64.urlsafe_b64encode(raw)):
        out.add(enc)
        out.add(enc.rstrip(b"="))
    return {n for n in out if len(n) >= 8}


def _exercise_and_snapshot(
    materialized_dataset: SyntheticDataset, data_dir: Path
) -> dict[Path, bytes]:
    settings = load_settings(None, {"data_dir": str(data_dir), "embedding": {"provider": "fake"}})
    svc = build_services(settings, embedder=HashEmbedder(dim=384))  # real Chroma on disk
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(data_dir / "logs" / "memkeep.log", encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    old_level = root.level
    root.setLevel(logging.DEBUG)
    root.addHandler(handler)
    try:
        stats = svc.pipeline.ingest_all(
            discover_agent_roots([materialized_dataset.homes]), full=True
        )
        assert stats.files_error == 0
        assert svc.embed_pending() > 0
        backend = LocalBackend(svc, fallback_cwd="")
        for q in materialized_dataset.golden_queries()[:20]:
            backend.search(
                SearchMemoryInput(query=q["query"], repo=(q.get("filters") or {}).get("repo"))
            )
        backend.handoff(HandoffInput(repo="acme-billing", branch="main"))
        redactions = int(svc.store.db.scalar("SELECT COUNT(*) FROM redaction_events"))
        assert redactions > 0  # the redactor ran; the byte scan below is the real check
        # scan while the WAL still holds recent pages, then again after a checkpoint
        files_before = {p: p.read_bytes() for p in data_dir.rglob("*") if p.is_file()}
        svc.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        handler.close()
        svc.close()
    return files_before


def test_data_dir_bytes_contain_no_planted_secret(
    materialized_dataset: SyntheticDataset, tmp_path: Path
) -> None:
    data_dir = tmp_path / "data"
    files_before = _exercise_and_snapshot(materialized_dataset, data_dir)
    files_after = {p: p.read_bytes() for p in data_dir.rglob("*") if p.is_file()}
    names = {p.name for p in files_before}
    assert "memkeep.db" in names and "memkeep.log" in names
    assert any("chroma" in str(p) for p in files_before)
    values = all_sensitive_values(materialized_dataset.planted_secrets())
    assert len(set(values)) == 150
    leaks = []
    for value in sorted(set(values)):
        needles = _needles(value)
        for snapshot in (files_before, files_after):
            for path, blob in snapshot.items():
                if any(n in blob for n in needles):
                    leaks.append(f"{path.relative_to(data_dir)}: value #{values.index(value)}")
    assert sorted(set(leaks)) == []
