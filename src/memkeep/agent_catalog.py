"""Model choices reported by local agent clients and supported scheduling modes."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, TypedDict

from memkeep.agent_commands import find_agent_executable

AGENT_NAMES = {"codex": "Codex", "claude_code": "Claude Code", "antigravity": "Antigravity"}
EFFORTS = {
    "none": "No reasoning",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Very high",
    "max": "Max",
    "ultra": "Ultra",
    "persistent": "Persistent",
}
PERMISSIONS = {
    "default": (
        "Agent default",
        "Uses the rules configured on the agent and in this conversation.",
    ),
    "read": ("Read-only", "The Codex sandbox prevents changes to the project."),
    "plan": ("Plan mode", "The agent investigates and proposes a plan before editing."),
    "edit": (
        "Allow edits",
        "Allows edits according to CLI rules. Other actions may ask for approval.",
    ),
}
PERMISSION_ARGS: dict[str, dict[str, list[str]]] = {
    "codex": {"read": ["--sandbox", "read-only"], "edit": ["--sandbox", "workspace-write"]},
    "claude_code": {
        "plan": ["--permission-mode", "plan"],
        "edit": ["--permission-mode", "acceptEdits"],
    },
    "antigravity": {"plan": ["--mode", "plan"], "edit": ["--mode", "accept-edits"]},
}


class ModelChoice(TypedDict):
    value: str
    label: str
    efforts: list[str]


def _choice(value: Any, label: Any, levels: Any) -> ModelChoice | None:
    if not isinstance(value, str) or not re.fullmatch(r"[\w][\w ./:@+-]{0,119}", value):
        return None
    return {
        "value": value,
        "label": label if isinstance(label, str) and label else value,
        "efforts": [level for level in EFFORTS if isinstance(levels, list) and level in levels],
    }


def codex_models(path: Path) -> list[ModelChoice]:
    data = json.loads(path.read_text(encoding="utf-8"))
    models = []
    for entry in data["models"]:
        if entry.get("visibility") != "list":
            continue
        levels = [level.get("effort") for level in entry.get("supported_reasoning_levels") or []]
        if choice := _choice(entry.get("slug"), entry.get("display_name"), levels):
            models.append(choice)
    return models


def claude_models(output: str) -> list[ModelChoice]:
    for line in output.splitlines():
        event = json.loads(line)
        if event.get("type") != "control_response":
            continue
        response = event.get("response", {})
        if response.get("request_id") != "memkeep-catalog" or response.get("subtype") != "success":
            continue
        return [
            choice
            for entry in response["response"]["models"]
            if entry.get("value") != "default"
            and (
                choice := _choice(
                    entry.get("value"), entry.get("displayName"), entry.get("supportedEffortLevels")
                )
            )
        ]
    return []


def antigravity_models(output: str) -> list[ModelChoice]:
    models: dict[str, ModelChoice] = {}
    for line in output.splitlines():
        slug, sep, label = line.partition("\t")
        if not sep or not label.strip():
            continue
        base, _, level = slug.rpartition("-")
        # The CLI lists effort variants as separate entries such as gemini-4-neon-high.
        if level in EFFORTS and label.lower().endswith(f" ({level})"):
            if choice := _choice(base, label[: -(len(level) + 3)], []):
                models.setdefault(base, choice)["efforts"].append(level)
        elif choice := _choice(slug, label, []):
            models[slug] = choice
    for entry in models.values():
        entry["efforts"] = [level for level in EFFORTS if level in entry["efforts"]]
    return list(models.values())


def _probe(binary: Path, args: list[str], input_text: str = "") -> str:
    result = subprocess.run(  # noqa: S603  # binary resolved via find_agent_executable
        [str(binary), *args],
        cwd=Path.home(),
        input=input_text,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=True,
    )
    return result.stdout


@lru_cache(maxsize=24)
def _models(agent: str, binary: Path, _refresh_window: int) -> list[ModelChoice]:
    try:
        if agent == "codex":
            root = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            return codex_models(root / "models_cache.json")
        if agent == "antigravity":
            return antigravity_models(_probe(binary, ["models"]))
        request = {
            "type": "control_request",
            "request_id": "memkeep-catalog",
            "request": {"subtype": "initialize"},
        }
        args = [
            "-p",
            "--verbose",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--setting-sources",
            "user",
        ]
        return claude_models(_probe(binary, args, json.dumps(request) + "\n"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return []


def agent_models(agent: str) -> list[ModelChoice]:
    binary = find_agent_executable(agent)
    return _models(agent, binary, int(time.monotonic() // 60)) if binary else []
