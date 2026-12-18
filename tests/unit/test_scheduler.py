from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from memkeep.scheduler import Scheduler, ScheduleRequest


@pytest.mark.parametrize("agent", ["codex", "claude_code", "antigravity"])
def test_new_conversation_runs_without_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str
) -> None:
    services = SimpleNamespace(
        data_dir=tmp_path,
        settings=SimpleNamespace(privacy=SimpleNamespace(offline=False)),
        redactor=SimpleNamespace(redact=lambda text: SimpleNamespace(findings=[], text=text)),
        db=SimpleNamespace(query_one=lambda *_: {"root_path": str(tmp_path), "name": "Projeto"}),
    )
    monkeypatch.setattr("memkeep.scheduler.find_agent_executable", lambda _: Path("agent.exe"))
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""))
    monkeypatch.setattr("memkeep.scheduler.subprocess.run", run)
    scheduler = Scheduler(services)
    when = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    scheduler.create(
        ScheduleRequest(
            session_id="__new__",
            prompt="continue",
            when=when,
            project="repo:abc",
            selected_agent=agent,
        )
    )
    task = scheduler.list()[0]
    assert not task["native_id"] and task["agent"] == agent
    scheduler.execute(task)
    assert scheduler.list()[0]["status"] == "completed"
    args = run.call_args.args[0]
    assert "resume" not in args and "--resume" not in args and "--conversation" not in args
    assert run.call_args.kwargs["cwd"] == str(tmp_path)


def test_schedule_execute_and_recover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {
        "native_session_id": "native-1",
        "agent": "codex",
        "cwd": str(tmp_path),
        "title": "Conversa",
        "root_path": str(tmp_path),
    }
    services = SimpleNamespace(
        data_dir=tmp_path,
        settings=SimpleNamespace(privacy=SimpleNamespace(offline=False)),
        redactor=SimpleNamespace(redact=lambda text: SimpleNamespace(findings=[], text=text)),
        db=SimpleNamespace(query_one=lambda *_: row),
    )
    monkeypatch.setattr("memkeep.scheduler.find_agent_executable", lambda _: Path("codex.exe"))
    monkeypatch.setattr(
        "memkeep.scheduler.agent_models",
        lambda _: [{"value": "model-x", "label": "Model X", "efforts": ["high"]}],
    )
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="resultado", stderr=""))
    monkeypatch.setattr("memkeep.scheduler.subprocess.run", run)
    scheduler = Scheduler(services)
    when = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    with pytest.raises(ValueError, match="effort level"):
        scheduler.create(
            ScheduleRequest(
                session_id="codex:native-1",
                prompt="continue",
                model="model-x",
                effort="max",
                when=when,
            )
        )
    with pytest.raises(ValueError, match="permission mode"):
        scheduler.create(
            ScheduleRequest(
                session_id="codex:native-1",
                prompt="continue",
                model="model-x",
                effort="high",
                when=when,
                permission="plan",
            )
        )
    scheduler.create(
        ScheduleRequest(
            session_id="codex:native-1",
            prompt="continue",
            model="model-x",
            effort="high",
            when=when,
        )
    )
    task = scheduler.list()[0]
    scheduler.execute(task)
    assert scheduler.list()[0]["status"] == "completed"
    args, options = run.call_args
    assert args[0][:4] == ["codex.exe", "exec", "resume", "native-1"]
    assert options["input"] == "continue"
    assert options["cwd"] == str(tmp_path)

    with sqlite3.connect(scheduler.path) as db:
        db.execute("UPDATE tasks SET status='running'")
    assert Scheduler(services).list()[0]["status"] == "interrupted"


def test_worker_runs_due_task_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    row = {
        "native_session_id": "n1",
        "agent": "codex",
        "cwd": str(tmp_path),
        "title": "Sessão",
        "root_path": str(tmp_path),
    }
    services = SimpleNamespace(
        data_dir=tmp_path,
        settings=SimpleNamespace(privacy=SimpleNamespace(offline=False)),
        redactor=SimpleNamespace(redact=lambda text: SimpleNamespace(findings=[], text=text)),
        db=SimpleNamespace(query_one=lambda *_: row),
    )
    monkeypatch.setattr("memkeep.scheduler.find_agent_executable", lambda _: Path("codex.exe"))
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout="ok", stderr=""))
    monkeypatch.setattr("memkeep.scheduler.subprocess.run", run)
    scheduler = Scheduler(services)
    scheduler.create(
        ScheduleRequest(
            session_id="codex:n1",
            prompt="continue",
            when=(datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
        )
    )
    scheduler.start()
    try:
        deadline = time.monotonic() + 8
        while scheduler.list()[0]["status"] != "completed" and time.monotonic() < deadline:
            time.sleep(0.1)
        assert scheduler.list()[0]["status"] == "completed"
        assert run.call_count == 1
    finally:
        scheduler.stop()


@pytest.mark.parametrize("agent", ["claude_code", "antigravity"])
def test_agent_command_uses_native_conversation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str
) -> None:
    services = SimpleNamespace(
        data_dir=tmp_path, redactor=SimpleNamespace(redact=lambda text: SimpleNamespace(text=text))
    )
    monkeypatch.setattr("memkeep.scheduler.find_agent_executable", lambda _: Path("agent.exe"))
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout="", stderr="indisponível"))
    monkeypatch.setattr("memkeep.scheduler.subprocess.run", run)
    scheduler = Scheduler(services)
    scheduler.execute(
        {
            "id": "missing",
            "agent": agent,
            "native_id": "native-2",
            "model": "m",
            "effort": "high",
            "prompt": "continue",
            "cwd": str(tmp_path),
        }
    )
    args = run.call_args.args[0]
    assert "native-2" in args and "--model" in args and "--effort" in args
