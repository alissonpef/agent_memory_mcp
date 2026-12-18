"""CLI entry points in-process (Typer runner)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from memkeep.cli import app
from memkeep.daemon import STATE_FILE, bind_address


def test_doctor_text_and_json(synthetic_dataset_homes: Path, tmp_data_dir: Path) -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["doctor", "--json", "--homes", str(synthetic_dataset_homes)])
    assert res.exit_code == 0, res.output
    report = json.loads(res.output)
    agents = report["agents"]
    assert agents["claude_code"]["files"] == 40
    assert agents["codex"]["files"] == 40
    assert agents["gemini_cli"]["files"] == 40
    assert agents["antigravity"]["found"] is True
    assert agents["antigravity"]["enabled"] is True
    res = runner.invoke(app, ["doctor", "--homes", str(synthetic_dataset_homes)])
    assert res.exit_code == 0
    assert "claude_code" in res.output


def test_mcp_no_v1_flag_reaches_the_server_builder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[bool] = []

    def fake_run(settings: object, **kw: object) -> None:
        seen.append(bool(kw["v1"]))

    monkeypatch.setattr("memkeep.mcp_server.stdio_shim.run_stdio", fake_run)
    runner = CliRunner()
    for flag in ([], ["--no-v1"]):
        res = runner.invoke(app, ["mcp", "--data-dir", str(tmp_path), "--no-autostart", *flag])
        assert res.exit_code == 0, res.output
    assert seen == [True, False]


def test_status_watch_refreshes_until_interrupted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr("time.sleep", fake_sleep)
    res = CliRunner().invoke(
        app, ["status", "--watch", "--interval", "0.5", "--data-dir", str(tmp_path)]
    )
    assert res.exit_code == 0 and sleeps == [0.5, 0.5]
    assert res.output.count("no index yet") == 2


def test_bind_address_is_loopback_unless_in_container() -> None:
    assert bind_address("127.0.0.1", {}) == "127.0.0.1"
    assert bind_address("127.0.0.1", {"MEMKEEP_IN_CONTAINER": "1"}) == "0.0.0.0"  # noqa: S104  # expected container bind
    with pytest.raises(ValueError, match="loopback"):
        bind_address("0.0.0.0", {"MEMKEEP_IN_CONTAINER": "1"})  # noqa: S104  # rejected explicit wildcard
    with pytest.raises(ValueError, match="loopback"):
        bind_address("192.168.0.4", {})


def test_stop_without_daemon_and_refuses_foreign_pid(tmp_path: Path) -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["stop", "--data-dir", str(tmp_path)])
    assert res.exit_code == 1
    assert "no daemon" in res.output
    # a live pid that is not memkeep (this pytest process) must never be signalled
    (tmp_path / STATE_FILE).write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    res = runner.invoke(app, ["stop", "--data-dir", str(tmp_path)])
    assert res.exit_code == 2
    assert "not a memkeep process" in res.output
