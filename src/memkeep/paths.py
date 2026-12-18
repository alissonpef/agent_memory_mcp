"""Discovery of agent homes, memkeep data dir and cross-platform path normalization."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlparse

import platformdirs

from memkeep.models.canonical import Agent

APP_NAME = "memkeep"
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:([\\/]|$)")


@dataclass
class AgentRoots:
    """Directories that hold transcripts for each agent (only existing ones)."""

    roots: dict[Agent, list[Path]] = field(default_factory=dict)
    # Base config dirs (``.claude``, ``.codex``...) where they exist, for doctor/inspection.
    bases: dict[Agent, list[Path]] = field(default_factory=dict)

    def add(self, agent: Agent, base: Path, root: Path) -> None:
        if not root.is_dir():
            return
        lst = self.roots.setdefault(agent, [])
        if all(not _same_path(root, r) for r in lst):
            lst.append(root)
        blst = self.bases.setdefault(agent, [])
        if all(not _same_path(base, b) for b in blst):
            blst.append(base)


def _same_path(a: Path, b: Path) -> bool:
    return normalize_path(str(a)) == normalize_path(str(b))


def is_windows_path(p: str) -> bool:
    return bool(_WINDOWS_DRIVE.match(p)) or p.startswith("\\\\") or p.startswith("//")


def normalize_path(p: str) -> str:
    """Normalize a filesystem path for alias comparison.

    Separators become ``/``, trailing separators are removed, ``file://`` URIs are decoded and
    Windows-style paths (drive letter or UNC, or any path when running on Windows) are casefolded,
    because the Windows filesystem is case-insensitive.
    """
    s = p.strip()
    if s.startswith("file://"):
        parsed = urlparse(s)
        s = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:", s):
            s = s[1:]
        if parsed.netloc and parsed.netloc != "localhost":
            s = f"//{parsed.netloc}{s}"
    unc = s.startswith("\\\\") or s.startswith("//")
    s = s.replace("\\", "/")
    s = re.sub(r"/{2,}", "/", s)
    if unc:
        s = "/" + s
    if len(s) > 1:
        s = s.rstrip("/")
        if re.fullmatch(r"[A-Za-z]:", s):
            s += "/"
    if is_windows_path(p) or (sys.platform == "win32" and not s.startswith("/")) or unc:
        s = s.casefold()
    return s


def path_basename(p: str) -> str:
    norm = p.replace("\\", "/").rstrip("/")
    return norm.rsplit("/", 1)[-1] if norm else norm


def _homes_from(paths: Iterable[Path]) -> list[Path]:
    """A path is a home if it contains agent dirs; otherwise its children are inspected."""
    homes: list[Path] = []
    markers = (".claude", ".codex", ".gemini")
    for p in paths:
        if not p.is_dir():
            continue
        if any((p / m).is_dir() for m in markers):
            homes.append(p)
            continue
        for child in sorted(p.iterdir()):
            if child.is_dir() and any((child / m).is_dir() for m in markers):
                homes.append(child)
    return homes


def _add_claude(roots: AgentRoots, base: Path) -> None:
    roots.add(Agent.CLAUDE_CODE, base, base / "projects")


def _add_codex(roots: AgentRoots, base: Path) -> None:
    roots.add(Agent.CODEX, base, base / "sessions")
    roots.add(Agent.CODEX, base, base / "archived_sessions")


def _add_gemini(roots: AgentRoots, base: Path) -> None:
    roots.add(Agent.GEMINI_CLI, base, base / "tmp")
    roots.add(Agent.ANTIGRAVITY, base / "antigravity", base / "antigravity")


def discover_agent_roots(
    homes: list[Path] | None = None,
    env: Mapping[str, str] | None = None,
    extra_roots: Iterable[str | Path] = (),
) -> AgentRoots:
    """Find transcript roots for every agent.

    With ``homes`` given (``--homes``), only those homes are scanned and agent env overrides are
    ignored. Otherwise the user's home is used together with ``CLAUDE_CONFIG_DIR`` and
    ``CODEX_HOME``.
    """
    env = os.environ if env is None else env
    roots = AgentRoots()
    if homes:
        home_list = _homes_from(homes)
        for h in home_list:
            _add_claude(roots, h / ".claude")
            _add_codex(roots, h / ".codex")
            _add_gemini(roots, h / ".gemini")
    else:
        home = Path.home()
        claude_dir = env.get("CLAUDE_CONFIG_DIR")
        _add_claude(roots, Path(claude_dir) if claude_dir else home / ".claude")
        codex_dir = env.get("CODEX_HOME")
        _add_codex(roots, Path(codex_dir) if codex_dir else home / ".codex")
        _add_gemini(roots, home / ".gemini")
    for extra in extra_roots:
        p = Path(extra)
        name = p.name.casefold()
        if name == ".claude":
            _add_claude(roots, p)
        elif name == ".codex":
            _add_codex(roots, p)
        elif name == ".gemini":
            _add_gemini(roots, p)
        else:
            for h in _homes_from([p]):
                _add_claude(roots, h / ".claude")
                _add_codex(roots, h / ".codex")
                _add_gemini(roots, h / ".gemini")
    return roots


def default_data_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get("MEMKEEP_DATA_DIR")
    if override:
        return Path(override)
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False))


def default_config_file(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get("MEMKEEP_CONFIG")
    if override:
        return Path(override)
    return Path(platformdirs.user_config_dir(APP_NAME, appauthor=False)) / "config.toml"


def is_inside_onedrive(path: Path, env: Mapping[str, str] | None = None) -> bool:
    """True when ``path`` lives in a OneDrive-synced folder (SQLite there may corrupt)."""
    env = os.environ if env is None else env
    norm = normalize_path(str(path)).casefold()
    # synced roots are named "OneDrive" or "OneDrive - <Organization>"
    if any(part == "onedrive" or part.startswith("onedrive - ") for part in norm.split("/")):
        return True
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        root = env.get(var)
        if root:
            r = normalize_path(root).casefold()
            if norm == r or norm.startswith(r + "/"):
                return True
    return False


def config_resource_dir() -> Path:
    """Directory with packaged configs (wheel) or the repo's ``configs/`` (editable install)."""
    pkg = Path(__file__).resolve().parent
    packaged = pkg / "_configs"
    if packaged.is_dir():
        return packaged
    repo = pkg.parent.parent / "configs"
    return repo
