"""`forget` (RF-15): delete a session or repo, tombstone it, and drop its vectors."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import clone_services
from typer.testing import CliRunner

from memkeep.backend import LocalBackend
from memkeep.cli import app
from memkeep.daemon import Services
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import MemkeepToolError
from memkeep.paths import discover_agent_roots
from memkeep.store.vectors import CHUNKS_PREFIX, ChromaStore, InMemoryVectorStore, collection_name


def _a_main_session(svc: Services, repo_name: str = "acme-billing") -> str:
    row = svc.db.query(
        """SELECT s.session_id FROM sessions s JOIN repos r ON r.repo_id = s.repo_id
           WHERE r.name = ? AND s.parent_session_id IS NULL AND s.active_message_count > 0
           ORDER BY s.session_id LIMIT 1""",
        (repo_name,),
    )[0]
    return str(row[0])


def test_forget_session_removes_rows_vectors_and_survives_reingest(
    ingested: Services, synthetic_homes: Path, tmp_path: Path
) -> None:
    svc = clone_services(ingested, tmp_path / "data")
    try:
        backend = LocalBackend(svc)
        sid = _a_main_session(svc)
        chunk_ids = [
            r[0] for r in svc.db.query("SELECT chunk_id FROM chunks WHERE session_id = ?", (sid,))
        ]
        assert chunk_ids
        vectors = svc.vectors
        assert isinstance(vectors, InMemoryVectorStore)
        col = svc.chunk_collection
        assert any(vectors.metadata(col, c) for c in chunk_ids)

        stats = backend.forget(session_id=sid)
        assert stats["sessions"] == 1 and stats["chunks"] == len(chunk_ids)
        assert svc.store.get_session(sid) is None
        assert not svc.db.query("SELECT 1 FROM messages WHERE session_id = ?", (sid,))
        assert all(vectors.metadata(col, c) is None for c in chunk_ids)
        res = backend.search(SearchMemoryInput(query="cliente HTTP", repo="acme-billing", limit=50))
        assert all(h.session_id != sid for h in res.hits)

        # the tombstone keeps a full re-ingest from bringing it back
        svc.pipeline.ingest_all(discover_agent_roots([synthetic_homes]), full=True)
        assert svc.store.get_session(sid) is None

        with pytest.raises(MemkeepToolError) as exc:
            backend.forget(session_id=sid)
        assert exc.value.code == "SESSION_NOT_FOUND"
    finally:
        svc.close()


def test_forget_repo_removes_every_session(ingested: Services, tmp_path: Path) -> None:
    svc = clone_services(ingested, tmp_path / "data")
    try:
        backend = LocalBackend(svc)
        before = svc.db.query(
            "SELECT COUNT(*) FROM sessions s JOIN repos r ON r.repo_id = s.repo_id "
            "WHERE r.name = 'acme-billing'"
        )[0][0]
        assert before > 0
        stats = backend.forget(repo="acme-billing")
        assert stats["sessions"] == before
        assert not svc.db.query("SELECT 1 FROM repos WHERE name = 'acme-billing'")
        with pytest.raises(MemkeepToolError) as exc:
            backend.search(SearchMemoryInput(query="cliente HTTP", repo="acme-billing"))
        assert exc.value.code == "REPO_NOT_FOUND"
    finally:
        svc.close()


def test_cli_forget_drops_chroma_vectors_without_loading_embedder(
    synthetic_homes: Path, tmp_data_dir: Path
) -> None:
    """Regression: forget only dropped vectors when the embedder was already loaded in the
    process, so a local `memkeep forget` left the session's vectors in Chroma (D-030)."""
    runner = CliRunner()
    base = ["--data-dir", str(tmp_data_dir)]
    res = runner.invoke(
        app, ["ingest", *base, "--homes", str(synthetic_homes), "--embedder", "fake", "--json"]
    )
    assert res.exit_code == 0, res.output
    import sqlite3

    with sqlite3.connect(tmp_data_dir / "memkeep.db") as db:
        sid, model = db.execute(
            """SELECT c.session_id, c.embedded_model FROM chunks c
               WHERE c.embedded_model IS NOT NULL ORDER BY c.chunk_rowid LIMIT 1"""
        ).fetchone()
        n_vec = db.execute(
            "SELECT COUNT(*) FROM chunks WHERE session_id = ? AND embedded_model IS NOT NULL",
            (sid,),
        ).fetchone()[0]
    col = collection_name(CHUNKS_PREFIX, model)
    chroma = ChromaStore(tmp_data_dir / "chroma")
    before = chroma.count(col)
    del chroma

    # no --embedder here: the configured default (sentence_transformers) must not be loaded
    res = runner.invoke(app, ["forget", *base, "--session", sid, "--yes"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.stdout)["sessions"] == 1

    assert ChromaStore(tmp_data_dir / "chroma").count(col) == before - n_vec
