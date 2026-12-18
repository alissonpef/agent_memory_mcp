"""Inspect local agent transcript formats WITHOUT reading content into the report.

The report holds only field names, JSON value types, counts, CLI versions and sizes. It never
contains message text, full paths, account ids or e-mails. SQLite files are opened read-only
(``mode=ro``). The result is compared to ``tests/contract/expected_schemas/*.json``: new fields
are warnings, missing required fields are failures.

Usage:
    uv run python -m memkeep.parsers.inspect_formats [--homes DIR ...] \
        [--out docs/guides/formats/local_report.json]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from memkeep.models.canonical import Agent
from memkeep.parsers.discovery import discover
from memkeep.parsers.schema_check import iter_complete_json_lines as _iter_lines
from memkeep.parsers.schema_check import line_type
from memkeep.paths import discover_agent_roots

REPO = Path(__file__).resolve().parents[3]
EXPECTED_DIR = REPO / "tests" / "contract" / "expected_schemas"
_SAFE_KEY = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$\-]{0,47}$")
_VERSION = re.compile(r"^\d+\.\d+(\.\d+)?([.-][A-Za-z0-9]+)?$")
# Sub-objects whose keys are stable field names (not data-dependent keys).
_NESTED = {"message", "payload", "compactMetadata", "toolUseResult", "git"}


def _jtype(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _key(k: str) -> str:
    return k if _SAFE_KEY.match(k) else "<dynamic>"


class TypeStats:
    def __init__(self) -> None:
        self.count = 0
        self.fields: dict[str, Counter[str]] = defaultdict(Counter)
        self.field_presence: Counter[str] = Counter()

    def add(self, obj: dict[str, Any]) -> None:
        self.count += 1
        for k, v in obj.items():
            key = _key(k)
            self.field_presence[key] += 1
            self.fields[key][_jtype(v)] += 1
            if k in _NESTED and isinstance(v, dict):
                for k2, v2 in v.items():
                    nk = f"{key}.{_key(k2)}"
                    self.field_presence[nk] += 1
                    self.fields[nk][_jtype(v2)] += 1

    def to_json(self) -> dict[str, Any]:
        return {
            "count": self.count,
            "fields": {
                k: {"present": self.field_presence[k], "types": sorted(self.fields[k])}
                for k in sorted(self.fields)
            },
        }


def _content_block_types(agent: Agent, obj: dict[str, Any], out: Counter[str]) -> None:
    if agent is not Agent.CLAUDE_CODE:
        return
    msg = obj.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        for b in msg["content"]:
            if isinstance(b, dict):
                out[str(b.get("type", "<none>"))] += 1
    elif isinstance(msg, dict) and isinstance(msg.get("content"), str):
        out["<string>"] += 1


def _claude_branch_stats(path: Path) -> dict[str, int]:
    parents: dict[str, str | None] = {}
    children: Counter[str] = Counter()
    compact_missing = 0
    logical: dict[str, str | None] = {}
    for obj in _iter_lines(path):
        if not isinstance(obj, dict) or not obj.get("uuid"):
            continue
        u = obj["uuid"]
        p = obj.get("parentUuid")
        parents[u] = p
        logical[u] = obj.get("logicalParentUuid")
        if p:
            children[p] += 1
    for u, lp in logical.items():
        if parents.get(u) is None and lp and lp not in parents:
            compact_missing += 1
    return {
        "nodes": len(parents),
        "multi_child_nodes": sum(1 for c in children.values() if c > 1),
        "compact_boundary_missing_logical_parent": compact_missing,
    }


def _sqlite_schema(path: Path) -> dict[str, Any]:
    uri = f"{path.resolve().as_uri()}?mode=ro"
    out: dict[str, Any] = {}
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        return {"error": type(exc).__name__}
    try:
        tables = [
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        ]
        for t in tables:
            if not _SAFE_KEY.match(t):
                continue
            try:
                cols = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]
                rows = con.execute(
                    f'SELECT COUNT(*) FROM "{t}"'  # noqa: S608  # t validated against _SAFE_KEY
                ).fetchone()[0]
            except sqlite3.Error:
                continue
            out[t] = {"columns": [_key(c) for c in cols], "rows": rows}
    finally:
        con.close()
    return out


def _record_line_stats(
    agent: Agent, obj: Any, stats: dict[str, TypeStats], counters: dict[str, Any]
) -> None:
    if not isinstance(obj, dict):
        counters["bad_lines"] += 1
        return
    t = line_type(agent, obj)
    stats[t].add(obj)
    _content_block_types(agent, obj, counters["blocks"])
    v = obj.get("version")
    if agent is Agent.CLAUDE_CODE and isinstance(v, str) and _VERSION.match(v):
        counters["versions"][v] += 1
    payload = obj.get("payload")
    cv = payload.get("cli_version") if isinstance(payload, dict) else None
    if agent is Agent.CODEX and isinstance(cv, str) and _VERSION.match(cv):
        counters["versions"][cv] += 1


def _process_format_file(
    agent: Agent,
    f: Any,
    stats: dict[str, TypeStats],
    counters: dict[str, Any],
) -> None:
    if f.format == "sqlite":
        counters["sqlite"][f.path.name] = _sqlite_schema(f.path)
        return
    if f.role == "ignored":
        return
    counters["sizes"].append(f.path.stat().st_size)
    if f.format == "json":
        try:
            obj = json.loads(f.path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            counters["bad_lines"] += 1
            return
        if isinstance(obj, dict):
            stats["<legacy-json-root>"].add(obj)
            for m in obj.get("messages", []) or []:
                if isinstance(m, dict):
                    stats[f"legacy/{m.get('type', '<none>')}"].add(m)
        return
    for obj in _iter_lines(f.path):
        _record_line_stats(agent, obj, stats, counters)
    if agent is Agent.CLAUDE_CODE and f.role == "main":
        counters["branch_totals"].update(_claude_branch_stats(f.path))


def inspect_agent(agent: Agent, roots: list[Path]) -> dict[str, Any]:
    files = list(discover(agent, roots))
    stats: dict[str, TypeStats] = defaultdict(TypeStats)
    counters: dict[str, Any] = {
        "blocks": Counter(),
        "versions": Counter(),
        "bad_lines": 0,
        "sizes": [],
        "branch_totals": Counter(),
        "sqlite": {},
    }
    roles = Counter(f.role for f in files)
    for f in files:
        _process_format_file(agent, f, stats, counters)
    sizes = counters["sizes"]
    report: dict[str, Any] = {
        "files": roles.get("main", 0),
        "subagent_files": roles.get("subagent", 0),
        "ignored_files": roles.get("ignored", 0),
        "total_bytes": sum(sizes),
        "max_file_bytes": max(sizes) if sizes else 0,
        "bad_lines": counters["bad_lines"],
        "cli_versions": dict(sorted(counters["versions"].items())),
        "line_types": {k: v.to_json() for k, v in sorted(stats.items())},
    }
    if counters["blocks"]:
        report["content_block_types"] = dict(sorted(counters["blocks"].items()))
    if counters["branch_totals"]:
        report["branching"] = dict(sorted(counters["branch_totals"].items()))
    if counters["sqlite"]:
        report["sqlite"] = counters["sqlite"]
    return report


def _codex_aux(bases: list[Path]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for base in bases:
        for db in sorted(base.glob("*.sqlite")):
            if _SAFE_KEY.match(db.stem):
                out[db.name] = _sqlite_schema(db)
    return out


def check_expected(agent: str, report: dict[str, Any]) -> dict[str, list[str]]:
    path = EXPECTED_DIR / f"{agent}.json"
    result: dict[str, list[str]] = {"missing_required": [], "new_fields": []}
    if not path.is_file():
        return result
    expected = json.loads(path.read_text(encoding="utf-8"))
    for t, spec in expected.get("line_types", {}).items():
        observed = report.get("line_types", {}).get(t)
        if not observed:
            continue
        fields = observed["fields"]
        for req in spec.get("required", []):
            if fields.get(req, {}).get("present", 0) < observed["count"]:
                result["missing_required"].append(f"{t}.{req}")
        known = set(spec.get("required", [])) | set(spec.get("optional", []))
        for fld in fields:
            if "." not in fld and fld not in known:
                result["new_fields"].append(f"{t}.{fld}")
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--homes", type=Path, nargs="*", default=None)
    ap.add_argument(
        "--out", type=Path, default=REPO / "docs" / "guides" / "formats" / "local_report.json"
    )
    args = ap.parse_args()
    roots = discover_agent_roots(args.homes or None)
    agents: dict[str, Any] = {}
    failures = 0
    for agent in (Agent.CLAUDE_CODE, Agent.CODEX, Agent.GEMINI_CLI, Agent.ANTIGRAVITY):
        agent_roots = roots.roots.get(agent, [])
        rep: dict[str, Any] = inspect_agent(agent, agent_roots) if agent_roots else {"files": 0}
        rep["found"] = bool(agent_roots)
        if agent is Agent.CODEX:
            aux = _codex_aux(roots.bases.get(Agent.CODEX, []))
            if aux:
                rep["sqlite"] = aux
        check = check_expected(agent.value, rep)
        rep["schema_check"] = check
        failures += len(check["missing_required"])
        agents[agent.value] = rep
    report = {
        "report_version": 1,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%d"),
        "generator": "memkeep.parsers.inspect_formats",
        "platform": sys.platform,
        "agents": agents,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1, sort_keys=False) + "\n", encoding="utf-8")
    sys.stdout.write(f"wrote {args.out.name}; schema failures={failures}\n")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
