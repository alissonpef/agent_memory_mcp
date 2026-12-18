"""Native tool name → canonical kind, plus extraction of paths and shell commands.

Names verified per agent in docs/formats/*.md (sections "Ferramentas").
"""

from __future__ import annotations

import json
import re
import shlex
from typing import Any

from memkeep.models.canonical import Agent, ToolKind

_EXACT: dict[Agent, dict[str, ToolKind]] = {
    Agent.CLAUDE_CODE: {
        "Edit": "file_edit",
        "MultiEdit": "file_edit",
        "Write": "file_edit",
        "NotebookEdit": "file_edit",
        "Read": "file_read",
        "NotebookRead": "file_read",
        "Bash": "shell",
        "PowerShell": "shell",
        "BashOutput": "shell",
        "Grep": "search",
        "Glob": "search",
        "LS": "file_read",
        "TodoWrite": "plan",
        "ExitPlanMode": "plan",
        "WebFetch": "web",
        "WebSearch": "web",
    },
    Agent.CODEX: {
        "apply_patch": "file_edit",
        "shell": "shell",
        "exec_command": "shell",
        "local_shell": "shell",
        "unified_exec": "shell",
        "write_stdin": "shell",
        "update_plan": "plan",
        "web_search": "web",
        "view_image": "file_read",
    },
    Agent.GEMINI_CLI: {
        "replace": "file_edit",
        "write_file": "file_edit",
        "edit": "file_edit",
        "read_file": "file_read",
        "read_many_files": "file_read",
        "list_directory": "file_read",
        "run_shell_command": "shell",
        "glob": "search",
        "grep_search": "search",
        "search_file_content": "search",
        "write_todos": "plan",
        "enter_plan_mode": "plan",
        "exit_plan_mode": "plan",
        "web_fetch": "web",
        "google_web_search": "web",
    },
    Agent.ANTIGRAVITY: {
        "run_command": "shell",
        "edit_file": "file_edit",
        "write_file": "file_edit",
        "write_to_file": "file_edit",
        "replace_file_content": "file_edit",
        "read_file": "file_read",
        "view_file": "file_read",
        "list_dir": "file_read",
        "grep_search": "search",
        "find_by_name": "search",
        "update_steps": "plan",
        "manage_task": "plan",
        "read_url_content": "web",
        "search_web": "web",
    },
}

_MCP_DOUBLE = re.compile(r"^mcp__[^_].*__.+$")
_MCP_SINGLE = re.compile(r"^mcp_[A-Za-z0-9-]+_.+$")

_PATH_KEYS = (
    "file_path",
    "path",
    "absolute_path",
    "notebook_path",
    "filename",
    "Path",
    "TargetFile",
    "AbsolutePath",
    "target_file",
)
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.MULTILINE)
_COMMAND_KEYS = ("command", "cmd", "CommandLine", "commandLine")


def canonical_kind(agent: Agent, name: str) -> ToolKind:
    if name in _EXACT.get(agent, {}):
        return _EXACT[agent][name]
    if _MCP_DOUBLE.match(name) or _MCP_SINGLE.match(name):
        return "mcp"
    if name.startswith("tracker_"):
        return "plan"
    return "other"


def _as_dict(args: Any) -> dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            obj = json.loads(args)
        except ValueError:
            return {"input": args}
        return obj if isinstance(obj, dict) else {"input": args}
    return {}


def extract_paths(name: str, args: Any) -> list[str]:
    d = _as_dict(args)
    out: list[str] = []
    for k in _PATH_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v:
            out.append(v)
    for k in ("paths", "file_paths"):
        v = d.get(k)
        if isinstance(v, list):
            out += [x for x in v if isinstance(x, str)]
    patch = d.get("input") if name == "apply_patch" else d.get("patch")
    if isinstance(patch, str):
        out += [m.strip() for m in _PATCH_FILE.findall(patch)]
    return list(dict.fromkeys(out))  # dedupe, keep first-seen order


MIN_SHELL_WRAPPER_ARGS = 3


def extract_command(args: Any) -> str | None:
    d = _as_dict(args)
    for k in _COMMAND_KEYS:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            parts: list[str] = list(v)
            # ["bash", "-lc", "<script>"] → the script itself
            if (
                len(parts) >= MIN_SHELL_WRAPPER_ARGS
                and parts[1] in ("-lc", "-c")
                and parts[0].endswith(("bash", "sh"))
            ):
                return parts[2].strip()
            return shlex.join(parts)
    return None
