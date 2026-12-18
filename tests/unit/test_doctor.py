"""Phase 0, criterion 2: `memkeep doctor --json` on the synthetic Claude home."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from memkeep.eval.datasets import SyntheticDataset


def test_doctor_json_counts_synthetic_claude_sessions(
    synthetic_dataset: SyntheticDataset, tmp_path: Path
) -> None:
    home = synthetic_dataset.homes / "claude"
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("MEMKEEP_", "CLAUDE_", "CODEX_"))
    }
    env.update(HOME=str(home), USERPROFILE=str(home), MEMKEEP_DATA_DIR=str(tmp_path / "data"))
    proc = subprocess.run(
        [sys.executable, "-m", "memkeep.cli", "doctor", "--json"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    report = json.loads(proc.stdout)
    claude = report["agents"]["claude_code"]
    assert claude["found"] is True
    assert claude["files"] == 40
    assert claude["subagent_files"] == 8
    assert report["agents"]["codex"]["found"] is False
