"""Redaction eval (PRD 6.3): planted-secret recall by type and negative false-positive rate."""

from __future__ import annotations

import json

from memkeep.eval.datasets import SyntheticDataset, resolve_json_path, secret_material
from memkeep.eval.retrieval import ExperimentResult
from memkeep.redact.engine import Redactor


def _covered(spans: list[tuple[int, int, str]], text: str, value: str) -> bool:
    start = text.find(value)
    return start >= 0 and any(s <= start and start + len(value) <= e for s, e, _ in spans)


def run_redaction(ds: SyntheticDataset) -> ExperimentResult:
    """``ds`` must be a materialized copy (real-format fake secrets, see ``materialize_tree``)."""
    redactor = Redactor(salt=b"eval")
    res = ExperimentResult("redaction", "planted secrets and negatives vs the redactor")
    per: dict[str, list[int]] = {}
    cache: dict[str, list[str]] = {}
    missed: list[str] = []
    for p in ds.planted_secrets():
        lines = cache.setdefault(
            p["file"], (ds.root / p["file"]).read_text(encoding="utf-8").splitlines()
        )
        doc = json.loads("\n".join(lines) if p["line"] is None else lines[p["line"] - 1])
        text = resolve_json_path(doc, p["json_path"])
        _, value = secret_material(p["type"], int(p["n"]))
        ok = _covered(redactor.find(text), text, value)
        per.setdefault(p["type"], []).append(int(ok))
        if not ok:
            missed.append(f"{p['secret_id']}:{p['type']}")
    total = sum(len(v) for v in per.values())
    hit = sum(sum(v) for v in per.values())
    res.metrics["redaction_recall"] = round(hit / total, 4) if total else 0.0
    for t, v in sorted(per.items()):
        res.metrics[f"redaction_recall.{t}"] = round(sum(v) / len(v), 4)
    negatives = ds.negatives()
    flagged = [n["neg_id"] for n in negatives if redactor.find(n["context"])]
    res.metrics["redaction_fp_rate"] = round(len(flagged) / len(negatives), 4) if negatives else 0.0
    res.metrics["planted"] = float(total)
    res.metrics["negatives"] = float(len(negatives))
    res.params = {"redactor": "memkeep.redact.engine"}
    res.per_query = [{"missed": m} for m in missed] + [{"false_positive": f} for f in flagged]
    return res
