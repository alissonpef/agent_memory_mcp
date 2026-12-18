"""Redaction quality on the synthetic dataset (RNF-07, RNF-08; PRD 7.1 criterion 3)."""

from __future__ import annotations

import json
from collections import Counter

from memkeep.eval.datasets import SyntheticDataset, resolve_json_path, secret_material
from memkeep.redact.engine import Redactor


def _covered(spans: list[tuple[int, int, str]], text: str, value: str) -> bool:
    start = text.find(value)
    return start >= 0 and any(s <= start and start + len(value) <= e for s, e, _ in spans)


def test_recall_supported_types_is_one(materialized_dataset: SyntheticDataset) -> None:
    """150 planted secrets of 20 types, every occurrence in the string where it was planted."""
    redactor = Redactor(salt=b"recall")
    planted = materialized_dataset.planted_secrets()
    ids = {p["secret_id"] for p in planted}
    assert len(ids) == 150 and len({p["type"] for p in planted}) == 20
    lines: dict[str, list[str]] = {}
    missed: set[str] = set()
    for p in planted:
        src = lines.setdefault(
            p["file"],
            (materialized_dataset.root / p["file"]).read_text(encoding="utf-8").splitlines(),
        )
        doc = json.loads("\n".join(src) if p["line"] is None else src[p["line"] - 1])
        text = resolve_json_path(doc, p["json_path"])
        _, value = secret_material(p["type"], int(p["n"]))
        assert value in text, p["secret_id"]
        if not _covered(redactor.find(text), text, value):
            missed.add(f"{p['secret_id']}:{p['type']}")
    recall = (len(ids) - len({m.split(":")[0] for m in missed})) / len(ids)
    assert sorted(missed) == []
    assert recall == 1.0


def test_false_positive_rate_below_2pct(synthetic_dataset: SyntheticDataset) -> None:
    redactor = Redactor(salt=b"fp")
    negatives = synthetic_dataset.negatives()
    assert len(negatives) == 300
    flagged = Counter(n["type"] for n in negatives if redactor.find(n["context"]))
    assert sum(flagged.values()) / len(negatives) <= 0.02, flagged
    assert flagged["git_sha"] == 0 and flagged["short_sha"] == 0 and flagged["uuid"] == 0
