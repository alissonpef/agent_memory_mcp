"""`memkeep doctor`: environment report (homes, file counts, CLI versions, warnings)."""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

from memkeep import __version__
from memkeep.config import Settings
from memkeep.models.canonical import Agent
from memkeep.parsers.discovery import discover
from memkeep.paths import default_config_file, discover_agent_roots, is_inside_onedrive

# CLI versions whose transcript format was validated (contract tests / Phase 0 inspection).
TESTED_VERSIONS: dict[Agent, tuple[str, ...]] = {
    Agent.CLAUDE_CODE: ("2.1.",),
    Agent.CODEX: ("0.",),
    Agent.GEMINI_CLI: (),
    Agent.ANTIGRAVITY: (),
}
_HEAD_BYTES = 64 * 1024
_MAX_VERSION_FILES = 300


def _versions_from_head(agent: Agent, path: Path) -> list[str]:
    try:
        with path.open("rb") as fh:
            head = fh.read(_HEAD_BYTES)
    except OSError:
        return []
    out: list[str] = []
    for raw in head.splitlines()[:200]:
        try:
            obj = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(obj, dict):
            continue
        if agent is Agent.CLAUDE_CODE and isinstance(obj.get("version"), str):
            out.append(obj["version"])
            break
        if agent is Agent.CODEX and obj.get("type") == "session_meta":
            payload = obj.get("payload") or {}
            if isinstance(payload, dict) and isinstance(payload.get("cli_version"), str):
                out.append(payload["cli_version"])
            break
    return out


def _claude_retention(bases: list[Path]) -> int | None:
    for base in bases:
        settings = base / "settings.json"
        if settings.is_file():
            try:
                value = json.loads(settings.read_text(encoding="utf-8")).get("cleanupPeriodDays")
            except (OSError, ValueError):
                continue
            if isinstance(value, int):
                return value
    return None


def build_report(settings: Settings, homes: list[Path] | None = None) -> dict[str, Any]:
    roots = discover_agent_roots(homes, extra_roots=settings.sources.extra_roots)
    agents: dict[str, Any] = {}
    warnings: list[str] = []
    for agent in (Agent.CLAUDE_CODE, Agent.CODEX, Agent.GEMINI_CLI, Agent.ANTIGRAVITY):
        agent_roots = roots.roots.get(agent, [])
        files = list(discover(agent, agent_roots))
        by_role = Counter(f.role for f in files)
        versions: Counter[str] = Counter()
        for f in [x for x in files if x.role in ("main", "subagent")][:_MAX_VERSION_FILES]:
            versions.update(_versions_from_head(agent, f.path))
        enabled = bool(getattr(settings.sources, agent.value))
        info: dict[str, Any] = {
            "found": bool(agent_roots),
            "enabled": enabled,
            "roots": [str(r) for r in agent_roots],
            "files": by_role.get("main", 0),
            "subagent_files": by_role.get("subagent", 0),
            "ignored_files": by_role.get("ignored", 0),
            "aux_files": by_role.get("aux", 0),
            "cli_versions": dict(sorted(versions.items())),
        }
        tested = TESTED_VERSIONS[agent]
        untested = [v for v in versions if tested and not v.startswith(tested)]
        if untested:
            warnings.append(f"{agent.value}: untested CLI versions {sorted(untested)}")
        agents[agent.value] = info
    retention = _claude_retention(roots.bases.get(Agent.CLAUDE_CODE, []))
    if agents["claude_code"]["found"]:
        days = retention if retention is not None else 30
        warnings.append(
            f"claude_code: transcripts older than {days} days are deleted by Claude Code "
            "(cleanupPeriodDays); keep `memkeep serve` running to ingest them in time"
        )
    if agents["gemini_cli"]["found"]:
        warnings.append("gemini_cli: sessions older than 30d are deleted by default (maxAge)")
    data_dir = settings.resolved_data_dir
    in_onedrive = is_inside_onedrive(data_dir)
    if in_onedrive:
        warnings.append(
            "data_dir is inside OneDrive: SQLite may get corrupted; set MEMKEEP_DATA_DIR "
            "or data_dir to a local, non-synced folder"
        )
    return {
        "version": __version__,
        "platform": os.name,
        "data_dir": str(data_dir),
        "data_dir_in_onedrive": in_onedrive,
        "config_file": str(default_config_file()),
        "offline": settings.privacy.offline,
        "agents": agents,
        "warnings": warnings,
    }


def render_text(report: dict[str, Any]) -> str:
    lines = [f"memkeep {report['version']}", f"data_dir: {report['data_dir']}"]
    for name, info in report["agents"].items():
        state = "found" if info["found"] else "not found"
        lines.append(
            f"- {name}: {state}, files={info['files']} subagents={info['subagent_files']} "
            f"ignored={info['ignored_files']} versions={info['cli_versions'] or '-'}"
        )
    for w in report["warnings"]:
        lines.append(f"! {w}")
    return "\n".join(lines)
