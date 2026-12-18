"""Locate agent executables, including binaries bundled with VS Code extensions."""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def find_agent_executable(agent: str, *, home: Path | None = None) -> Path | None:
    """Return an installed executable; never invoke an extension's private JS entry point."""
    commands = {"codex": "codex", "claude_code": "claude", "antigravity": "agy"}
    command = commands.get(agent)
    if command is None:
        return None
    found = shutil.which(command)
    if found and (os.name != "nt" or Path(found).suffix.lower() == ".exe"):
        return Path(found).resolve()
    home = home or Path.home()
    local_bin = home / ".local" / "bin"
    if agent == "antigravity":
        paths = [local_bin / ("agy.exe" if os.name == "nt" else "agy")]
        if os.name == "nt" and (appdata := os.environ.get("LOCALAPPDATA")):
            paths.insert(0, Path(appdata) / "agy" / "bin" / "agy.exe")
        return next((p.resolve() for p in paths if p.is_file()), None)
    if os.name != "nt":
        return None
    extensions = home / ".vscode" / "extensions"
    pattern = {
        "codex": "openai.chatgpt-*/bin/windows-x86_64/codex.exe",
        "claude_code": "anthropic.claude-code-*/resources/native-binary/claude.exe",
    }.get(agent)
    if not pattern or not extensions.is_dir():
        return None
    candidates = [p for p in extensions.glob(pattern) if p.is_file()]
    return max(candidates, key=lambda p: p.stat().st_mtime_ns, default=None)
