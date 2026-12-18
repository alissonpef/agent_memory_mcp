"""Vendored gitleaks rules: each compiles with Python ``re`` or is listed as omitted."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

from memkeep.redact.rules import default_rules

CONFIGS = Path(__file__).resolve().parents[2] / "configs" / "redaction"


def test_all_vendored_rules_compile_or_listed_incompatible() -> None:
    data = tomllib.loads((CONFIGS / "gitleaks_rules.toml").read_text(encoding="utf-8"))
    rules = data["rules"]
    incompatible_md = (CONFIGS / "INCOMPATIBLE.md").read_text(encoding="utf-8")
    omitted = set(re.findall(r"^\| `([^`]+)` \|", incompatible_md, re.MULTILINE))
    m = re.search(r"Vendored: (\d+) rules\. Omitted: (\d+)\.", incompatible_md)
    assert m is not None
    assert len(rules) == int(m.group(1)) and len(omitted) == int(m.group(2))
    failures = []
    for r in rules:
        assert r["id"] not in omitted, r["id"]
        try:
            re.compile(r["regex"])
            for allow in r.get("allowlists", []):
                for rx in allow.get("regexes", []):
                    re.compile(rx)
        except re.error as exc:
            failures.append(f"{r['id']}: {exc}")
    assert failures == []
    loaded = {r.id for r in default_rules()}
    assert {r["id"] for r in rules} <= loaded
