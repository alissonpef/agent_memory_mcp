"""Redactor against the synthetic dataset: every planted secret caught, no negative flagged."""

from __future__ import annotations

import json

from memkeep.eval.datasets import SyntheticDataset, resolve_json_path, secret_material
from memkeep.redact.engine import Redactor


def _covered(spans: list[tuple[int, int, str]], text: str, value: str) -> bool:
    start = text.find(value)
    end = start + len(value)
    return start >= 0 and any(s <= start and end <= e for s, e, _ in spans)


def test_all_planted_secrets_detected(materialized_dataset: SyntheticDataset) -> None:
    """Each planted occurrence, in the exact string where it was planted, is redacted."""
    redactor = Redactor(salt=b"test")
    planted = materialized_dataset.planted_secrets()
    assert len({p["secret_id"] for p in planted}) == 150
    missed = []
    cache: dict[str, list[str]] = {}
    for p in planted:
        path = materialized_dataset.root / p["file"]
        lines = cache.setdefault(p["file"], path.read_text(encoding="utf-8").splitlines())
        doc = json.loads("\n".join(lines) if p["line"] is None else lines[p["line"] - 1])
        text = resolve_json_path(doc, p["json_path"])
        _, value = secret_material(p["type"], int(p["n"]))
        if not _covered(redactor.find(text), text, value):
            missed.append(f"{p['secret_id']}:{p['type']}")
    assert missed == []


def test_negatives_not_flagged(synthetic_dataset: SyntheticDataset) -> None:
    redactor = Redactor(salt=b"test")
    negatives = synthetic_dataset.negatives()
    assert len(negatives) == 300
    flagged = [
        f"{neg['neg_id']}:{neg['type']}" for neg in negatives if redactor.find(neg["context"])
    ]
    assert flagged == []
