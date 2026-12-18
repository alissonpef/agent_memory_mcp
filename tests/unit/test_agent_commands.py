import os
from pathlib import Path

import pytest

from memkeep.agent_commands import find_agent_executable


@pytest.mark.skipif(os.name != "nt", reason="Uses Windows installation paths")
def test_finds_vscode_binary_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("memkeep.agent_commands.shutil.which", lambda _: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    binary = (
        tmp_path / ".vscode/extensions/anthropic.claude-code-1/resources/native-binary/claude.exe"
    )
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert find_agent_executable("claude_code", home=tmp_path) == binary
    assert find_agent_executable("antigravity", home=tmp_path) is None
    agy = tmp_path / "local/agy/bin/agy.exe"
    agy.parent.mkdir(parents=True)
    agy.touch()
    assert find_agent_executable("antigravity", home=tmp_path) == agy
