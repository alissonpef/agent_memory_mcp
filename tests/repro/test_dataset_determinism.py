"""Phase 0, criteria 3 and 4: the synthetic dataset is reproducible and carries no raw secret."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from memkeep.eval.datasets import PLACEHOLDER_RE, SyntheticDataset, all_sensitive_values
from memkeep.redact.engine import Redactor

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASETS = REPO_ROOT / "datasets"
SYNTHETIC_V1 = DATASETS / "synthetic" / "v1"
SEED = "20261213"

# Opaque blobs of the agents' own formats (thinking signatures, encrypted reasoning). The parsers
# never index them and they never reach the redactor; their random base64 would only measure the
# entropy detector against noise. Everything else is scanned.
STRUCTURAL_OPAQUE_KEYS = frozenset({"signature", "encrypted_content"})


def _generate(out: Path) -> None:
    subprocess.run(  # noqa: S603  # fixed python -m memkeep.eval.synthetic command
        [
            sys.executable,
            "-m",
            "memkeep.eval.synthetic",
            "--seed",
            SEED,
            "--out",
            str(out),
        ],
        check=True,
        cwd=REPO_ROOT,
        capture_output=True,
    )


def _tree(root: Path) -> dict[str, bytes]:
    return {
        f.relative_to(root).as_posix(): f.read_bytes()
        for f in sorted(root.rglob("*"))
        if f.is_file()
    }


def test_same_seed_same_bytes(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    _generate(a)
    _generate(b)
    tree_a, tree_b = _tree(a), _tree(b)
    assert tree_a.keys() == tree_b.keys()
    different = [k for k in tree_a if tree_a[k] != tree_b[k]]
    assert different == []
    committed = (SYNTHETIC_V1 / "MANIFEST.json").read_bytes()
    assert tree_a["MANIFEST.json"] == committed
    # the committed tree matches its own manifest (nothing edited by hand)
    manifest = json.loads(committed)
    assert set(manifest["files"]) == set(_tree(SYNTHETIC_V1)) - {"MANIFEST.json"}
    for rel, entry in manifest["files"].items():
        if "sha256" in entry:
            assert (
                hashlib.sha256((SYNTHETIC_V1 / rel).read_bytes()).hexdigest() == entry["sha256"]
            ), rel


def _strings(obj: Any, key: str | None = None) -> Iterator[tuple[str | None, str]]:
    if isinstance(obj, str):
        if key not in STRUCTURAL_OPAQUE_KEYS:
            yield key, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k, None)
            yield from _strings(v, k)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v, key)


def _dataset_strings(path: Path) -> Iterator[tuple[str | None, str]]:
    if path.suffix == ".db":
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            tables = [
                r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ]
            for t in tables:
                for row in con.execute(f'SELECT * FROM "{t}"'):  # noqa: S608  # t from sqlite_master
                    for v in row:
                        if isinstance(v, str):
                            yield t, v
        finally:
            con.close()
        return
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        yield from _strings(json.loads(text))
    elif path.suffix == ".jsonl":
        for line in text.splitlines():
            if line.strip():
                yield from _strings(json.loads(line))
    else:
        yield None, text


def test_no_raw_secrets_committed() -> None:
    redactor = Redactor(salt=b"test-no-raw-secrets", use_entropy=True)
    findings: list[str] = []
    placeholders = 0
    files = [f for f in sorted(DATASETS.rglob("*")) if f.is_file()]
    assert files, "datasets/ is empty"
    for f in files:
        for key, s in _dataset_strings(f):
            placeholders += len(PLACEHOLDER_RE.findall(s))
            for start, end, rule in redactor.find(s):
                findings.append(
                    f"{f.relative_to(DATASETS).as_posix()} [{key}] {rule}: {s[start:end][:12]}..."
                )
    assert findings == []
    ds = SyntheticDataset(SYNTHETIC_V1)
    planted = ds.planted_secrets()
    assert placeholders == len(planted)
    assert len({p["secret_id"] for p in planted}) == 150
    # none of the materialized values is present in raw form anywhere under datasets/
    values = set(all_sensitive_values(planted))
    raw = b"".join(f.read_bytes() for f in files)
    leaked = [v[:6] for v in values if v.encode() in raw]
    assert leaked == []
