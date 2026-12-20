"""Path normalization, agent home discovery and OneDrive detection."""

from __future__ import annotations

from pathlib import Path

import pytest

from memkeep.models.canonical import Agent
from memkeep.paths import (
    default_config_file,
    default_data_dir,
    discover_agent_roots,
    is_inside_onedrive,
    is_windows_path,
    normalize_path,
    path_basename,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (r"C:\Users\Dev\Work\Acme-Billing\\", "c:/users/dev/work/acme-billing"),
        ("file:///C:/Users/Dev/Work/acme%20billing", "c:/users/dev/work/acme billing"),
        (r"\\wsl$\Ubuntu\home\dev", "//wsl$/ubuntu/home/dev"),
        ("C:", "c:/"),
    ],
)
def test_normalize_windows_paths(monkeypatch: pytest.MonkeyPatch, raw: str, expected: str) -> None:
    monkeypatch.setattr("memkeep.paths.sys.platform", "win32")
    assert normalize_path(raw) == expected


def test_normalize_posix_path_keeps_case_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("memkeep.paths.sys.platform", "linux")
    assert normalize_path("/home/Dev//work/Acme/") == "/home/Dev/work/Acme"
    assert normalize_path("file:///home/dev/x") == "/home/dev/x"


def test_windows_path_detection_and_basename() -> None:
    assert is_windows_path(r"D:\x")
    assert is_windows_path(r"\\server\share")
    assert not is_windows_path("/home/dev")
    assert path_basename(r"C:\Users\dev\work\sigma-ml\\") == "sigma-ml"
    assert path_basename("/home/dev/work/ledger-cli") == "ledger-cli"


def test_discover_roots_from_homes_dir(synthetic_dataset_homes: Path) -> None:
    roots = discover_agent_roots([synthetic_dataset_homes])
    assert roots.roots[Agent.CLAUDE_CODE][0].name == "projects"
    assert {p.name for p in roots.roots[Agent.CODEX]} == {"sessions"}
    assert roots.roots[Agent.GEMINI_CLI][0].name == "tmp"
    assert roots.roots[Agent.ANTIGRAVITY][0].name == "antigravity"


def test_discover_roots_honors_env_overrides(tmp_path: Path) -> None:
    claude = tmp_path / "custom-claude"
    (claude / "projects").mkdir(parents=True)
    codex = tmp_path / "custom-codex"
    (codex / "sessions").mkdir(parents=True)
    (codex / "archived_sessions").mkdir()
    roots = discover_agent_roots(env={"CLAUDE_CONFIG_DIR": str(claude), "CODEX_HOME": str(codex)})
    assert roots.roots[Agent.CLAUDE_CODE] == [claude / "projects"]
    assert {p.name for p in roots.roots[Agent.CODEX]} == {"sessions", "archived_sessions"}


def test_extra_roots(tmp_path: Path) -> None:
    (tmp_path / "wsl" / ".claude" / "projects").mkdir(parents=True)
    roots = discover_agent_roots(homes=[tmp_path / "nothing"], extra_roots=[tmp_path / "wsl"])
    assert roots.roots[Agent.CLAUDE_CODE] == [tmp_path / "wsl" / ".claude" / "projects"]


def test_onedrive_detection(tmp_path: Path) -> None:
    assert is_inside_onedrive(Path(r"C:\Users\dev\OneDrive\Desktop\repo"), env={})
    assert is_inside_onedrive(Path(r"C:\Users\dev\OneDrive - Acme Corp\repo"), env={})
    assert not is_inside_onedrive(Path("/home/dev/onedrive-notes/x"), env={})
    root = tmp_path / "Sync Root"
    assert is_inside_onedrive(root / "x", env={"OneDriveCommercial": str(root)})
    assert not is_inside_onedrive(tmp_path / "data", env={})


def test_data_dir_and_config_overrides(tmp_path: Path) -> None:
    assert default_data_dir({"MEMKEEP_DATA_DIR": str(tmp_path)}) == tmp_path
    assert default_config_file({"MEMKEEP_CONFIG": str(tmp_path / "c.toml")}) == tmp_path / "c.toml"
    assert default_data_dir({}).name == "memkeep"
