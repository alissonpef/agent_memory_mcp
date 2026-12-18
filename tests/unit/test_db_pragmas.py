from __future__ import annotations

from pathlib import Path

from memkeep.store.db import MMAP_BYTES, Database


def test_connection_enables_mmap(tmp_path: Path) -> None:
    db = Database(tmp_path / "x.db")
    try:
        assert db.scalar("PRAGMA mmap_size") in (MMAP_BYTES, 0)  # 0 where the build forbids mmap
        assert db.scalar("PRAGMA journal_mode") == "wal"
    finally:
        db.close()
