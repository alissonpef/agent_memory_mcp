"""In-process verification of the synthetic dataset generator."""

from __future__ import annotations

import json
from pathlib import Path

from memkeep.eval.synthetic.writer import generate

SYNTHETIC_V1 = Path(__file__).resolve().parents[2] / "datasets" / "synthetic" / "v1"


def test_generate_in_process_matches_committed_manifest(tmp_path: Path) -> None:
    out = tmp_path / "v1"
    manifest = generate(20261213, out)
    committed = json.loads((SYNTHETIC_V1 / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest == committed
    assert manifest["counts"]["golden_queries"] == 200
    assert manifest["counts"]["golden_decisions"] == 80
    assert manifest["counts"]["planted_secrets_unique"] == 150
