"""Structural checks of agent history files against the expected schemas.

The expected schemas live in ``tests/contract/expected_schemas/<agent>.json`` and are shared by
``scripts/inspect_local_formats.py`` (real data, local only) and the contract tests (synthetic
dataset and anonymized fixtures). Only field *names* are checked, never values.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from memkeep.models.canonical import Agent

GEMINI_CONTROL_KEYS = ("$rewindTo", "$patch", "$set")


def _codex_type(obj: dict[str, Any]) -> str:
    t = str(obj.get("type", "<none>"))
    payload = obj.get("payload")
    if isinstance(payload, dict) and isinstance(payload.get("type"), str):
        return f"{t}/{payload['type']}"
    return t


def _gemini_type(obj: dict[str, Any]) -> str:
    for ctl in GEMINI_CONTROL_KEYS:
        if ctl in obj:
            return ctl
    if "sessionId" in obj and "projectHash" in obj:
        return "metadata"
    return f"message/{obj.get('type', '<none>')}"


def line_type(agent: Agent, obj: dict[str, Any]) -> str:
    """Name of the record type used as key in the expected schema."""
    if agent is Agent.CLAUDE_CODE:
        t = str(obj.get("type", "<none>"))
        return (
            f"system/{obj['subtype']}"
            if t == "system" and isinstance(obj.get("subtype"), str)
            else t
        )
    if agent is Agent.CODEX:
        return _codex_type(obj)
    if agent is Agent.GEMINI_CLI:
        return _gemini_type(obj)
    return str(obj.get("type", "<none>"))


def iter_complete_json_lines(path: Path) -> Iterator[dict[str, Any] | None]:
    """Yield parsed JSON objects of complete lines; ``None`` for invalid lines."""
    with path.open("rb") as fh:
        for raw in fh:
            if not raw.endswith(b"\n"):
                break
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                yield None
                continue
            yield obj if isinstance(obj, dict) else None


def load_expected(agent: Agent | str, expected_dir: Path) -> dict[str, Any]:
    name = agent.value if isinstance(agent, Agent) else agent
    data: dict[str, Any] = json.loads((expected_dir / f"{name}.json").read_text(encoding="utf-8"))
    return data


@dataclass
class SchemaCheckResult:
    files: int = 0
    records: int = 0
    invalid_lines: int = 0
    types_seen: Counter[str] = field(default_factory=Counter)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems and self.invalid_lines == 0


def _missing(obj: dict[str, Any], required: list[str]) -> list[str]:
    return [k for k in required if k not in obj]


@dataclass(frozen=True)
class _RecordTarget:
    agent: Agent
    expected: dict[str, Any]
    result: SchemaCheckResult


def _check_record(target: _RecordTarget, t: str, obj: dict[str, Any], where: str) -> None:
    expected, result = target.expected, target.result
    spec = expected.get("line_types", {}).get(t)
    if spec is None:
        return
    for k in _missing(obj, spec.get("required", [])):
        result.problems.append(f"{where}: {t} missing {k}")
    if target.agent is Agent.CODEX:
        req = expected.get("payload_required", {}).get(t)
        payload = obj.get("payload")
        if req and isinstance(payload, dict):
            for k in _missing(payload, req):
                result.problems.append(f"{where}: {t} payload missing {k}")
    if target.agent is Agent.GEMINI_CLI and t == "message/gemini":
        for tc in obj.get("toolCalls") or []:
            if isinstance(tc, dict):
                for k in _missing(tc, expected.get("tool_call_required", [])):
                    result.problems.append(f"{where}: toolCall missing {k}")


def check_file(
    agent: Agent, path: Path, expected: dict[str, Any], result: SchemaCheckResult, label: str
) -> None:
    result.files += 1
    target = _RecordTarget(agent=agent, expected=expected, result=result)
    if path.suffix == ".json":
        try:
            root = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            result.invalid_lines += 1
            return
        if not isinstance(root, dict):
            result.invalid_lines += 1
            return
        result.records += 1
        result.types_seen["<legacy-json-root>"] += 1
        _check_record(target, "<legacy-json-root>", root, label)
        for i, msg in enumerate(root.get("messages") or []):
            if isinstance(msg, dict):
                t = f"message/{msg.get('type', '<none>')}"
                result.types_seen[f"legacy/{msg.get('type', '<none>')}"] += 1
                _check_record(target, t, msg, f"{label}[{i}]")
        return
    for n, obj in enumerate(iter_complete_json_lines(path), start=1):
        if obj is None:
            result.invalid_lines += 1
            continue
        result.records += 1
        t = line_type(agent, obj)
        result.types_seen[t] += 1
        _check_record(target, t, obj, f"{label}:{n}")


def check_sqlite(
    path: Path, expected: dict[str, Any], result: SchemaCheckResult, label: str
) -> None:
    spec: dict[str, list[str]] = expected.get("sqlite", {})
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        for table, cols in spec.items():
            rows = con.execute(f"PRAGMA table_info({table})").fetchall()
            present = {r[1] for r in rows}
            if not rows:
                result.problems.append(f"{label}: table {table} missing")
                continue
            for c in cols:
                if c not in present:
                    result.problems.append(f"{label}: {table}.{c} missing")
    finally:
        con.close()
