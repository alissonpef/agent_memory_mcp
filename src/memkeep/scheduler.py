"""Persistent one-shot agent tasks, executed by the local daemon."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from memkeep.agent_catalog import AGENT_NAMES, PERMISSION_ARGS, agent_models
from memkeep.agent_commands import find_agent_executable

MAX_PROMPT_CHARS = 30000
MAX_MODEL_NAME_LEN = 120
MAX_OUTPUT_CHARS = 100000
TASK_TIMEOUT_S = 7200


@dataclass(frozen=True)
class ScheduleRequest:
    """Parameters needed to enqueue a scheduled one-shot agent task."""

    session_id: str
    prompt: str
    model: str = ""
    effort: str = ""
    when: str = ""
    permission: str = "default"
    project: str = ""
    selected_agent: str = ""


def _parse_scheduled_time(when: str) -> datetime:
    try:
        scheduled = datetime.fromisoformat(when)
    except ValueError as exc:
        raise ValueError("Invalid time.") from exc
    if scheduled.tzinfo is None:
        scheduled = scheduled.astimezone()
    scheduled = scheduled.astimezone(UTC)
    if scheduled <= datetime.now(UTC):
        raise ValueError("Choose a future time.")
    return scheduled


def _extract_codex_stdout(stdout: str) -> str:
    messages: list[str] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
            item = event.get("item", {})
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                messages.append(item.get("text", ""))
        except (ValueError, AttributeError):
            continue
    return "\n\n".join(messages) if messages else stdout


def _build_agent_cmd(task: dict[str, Any], binary: Path) -> list[str]:
    agent = task["agent"]
    model, effort, native = task["model"], task["effort"], task["native_id"]
    permission = task.get("permission", "default")
    permission_args = PERMISSION_ARGS[agent].get(permission, [])
    if agent == "codex":
        args = [str(binary), "exec", *permission_args]
        if native:
            args += ["resume", native]
        args += ["--json"]
    elif agent == "claude_code":
        args = [str(binary), "-p", "--output-format", "text"]
        if native:
            args += ["--resume", native]
        args += permission_args
    else:
        args = [str(binary)]
        if native:
            args += ["--conversation", native]
        args += [*permission_args, "--disable-slash-commands", "--print=" + task["prompt"]]
    if model:
        args += ["--model", model]
    if effort:
        args += (
            ["-c", f'model_reasoning_effort="{effort}"']
            if agent == "codex"
            else ["--effort", effort]
        )
    if agent == "codex":
        args += ["-"]
    return args


class Scheduler:
    def __init__(self, services: Any) -> None:
        self.services = services
        self.path = services.data_dir / "scheduled_tasks.db"
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        with closing(self.connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS tasks (
              id TEXT PRIMARY KEY, session_id TEXT NOT NULL, native_id TEXT NOT NULL,
              agent TEXT NOT NULL, cwd TEXT NOT NULL, title TEXT NOT NULL, model TEXT NOT NULL,
              effort TEXT NOT NULL, prompt TEXT NOT NULL, run_at TEXT NOT NULL,
              status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(tasks)")}
            if "permission" not in columns:
                db.execute(
                    "ALTER TABLE tasks ADD COLUMN permission TEXT NOT NULL DEFAULT 'default'"
                )
            db.execute(
                "UPDATE tasks SET status='interrupted', result=? WHERE status='running'",
                ("The service restarted. Check the conversation before retrying.",),
            )

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def list(self) -> list[dict[str, Any]]:
        with self.lock, closing(self.connect()) as db, db:
            return [
                dict(r)
                for r in db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 200")
            ]

    def _validate_inputs(self, req: ScheduleRequest) -> datetime:
        if self.services.settings.privacy.offline:
            raise ValueError("Offline mode is active; remote agents cannot run.")
        if not req.prompt.strip() or len(req.prompt) > MAX_PROMPT_CHARS:
            raise ValueError("Enter a prompt of up to 30,000 characters.")
        if self.services.redactor.redact(req.prompt).findings:
            raise ValueError("The prompt appears to contain a secret. Remove it before scheduling.")
        model = req.model
        if (
            len(model) > MAX_MODEL_NAME_LEN
            or model.startswith("-")
            or any(c in model for c in "\r\n\x00")
        ):
            raise ValueError("Invalid model name.")
        return _parse_scheduled_time(req.when)

    def _resolve_target(self, req: ScheduleRequest) -> tuple[str, dict[str, Any]]:
        if req.session_id == "__new__":
            if not req.project.startswith("repo:") or req.selected_agent not in AGENT_NAMES:
                raise ValueError("Choose a project and an agent to start a conversation.")
            repo = self.services.db.query_one(
                "SELECT root_path, name FROM repos WHERE repo_id=?", (req.project[5:],)
            )
            row = (
                {
                    "native_session_id": "",
                    "agent": req.selected_agent,
                    "cwd": repo["root_path"],
                    "title": "New conversation",
                    "root_path": repo["root_path"],
                }
                if repo
                else None
            )
            session_id = ""
        else:
            session_id = req.session_id
            row = self.services.db.query_one(
                "SELECT s.native_session_id, s.agent, s.cwd, s.title, r.root_path "
                "FROM sessions s LEFT JOIN repos r ON r.repo_id=s.repo_id "
                "WHERE s.session_id=? AND s.tombstoned=0 AND s.is_sidechain=0 "
                "AND s.format_version != 'placeholder' AND s.parent_session_id IS NULL",
                (session_id,),
            )
        if not row or row["agent"] not in AGENT_NAMES:
            raise ValueError("Choose a valid Codex, Claude, or Antigravity conversation.")
        return session_id, row

    def _validate_agent_options(self, agent: str, cwd: str | None, req: ScheduleRequest) -> str:
        if req.permission != "default" and req.permission not in PERMISSION_ARGS[agent]:
            raise ValueError("This permission mode is not available for the selected agent.")
        if not cwd or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
            raise ValueError("This conversation directory is not available on this machine.")
        executable = find_agent_executable(agent)
        if not executable:
            raise ValueError("Agent executable not found. Install the CLI and restart Memkeep.")
        if os.name == "nt" and executable.suffix.lower() in (".cmd", ".bat"):
            raise ValueError("This agent requires a native executable (.exe), not a .cmd script.")
        model = req.model.strip()
        if model or req.effort:
            choice = next((entry for entry in agent_models(agent) if entry["value"] == model), None)
            if choice is None:
                raise ValueError("Choose a model from this agent's list or use the default model.")
            if req.effort and req.effort not in choice["efforts"]:
                raise ValueError(
                    "This reasoning effort level is not available for the selected model."
                )
        return model

    def create(self, req: ScheduleRequest) -> None:
        scheduled = self._validate_inputs(req)
        session_id, row = self._resolve_target(req)
        cwd = row["cwd"] or row["root_path"]
        model = self._validate_agent_options(row["agent"], cwd, req)
        with self.lock, closing(self.connect()) as db, db:
            db.execute(
                "INSERT INTO tasks (id,session_id,native_id,agent,cwd,title,model,effort,prompt,"
                "run_at,status,result,created_at,permission) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex,
                    session_id,
                    row["native_session_id"],
                    row["agent"],
                    cwd,
                    row["title"] or row["native_session_id"],
                    model,
                    req.effort,
                    req.prompt,
                    scheduled.isoformat(),
                    "scheduled",
                    "",
                    datetime.now(UTC).isoformat(),
                    req.permission,
                ),
            )

    def cancel(self, task_id: str) -> None:
        with self.lock, closing(self.connect()) as db, db:
            db.execute(
                "UPDATE tasks SET status='cancelled' WHERE id=? AND status='scheduled'", (task_id,)
            )

    def start(self) -> None:
        self.thread = threading.Thread(target=self.loop, name="memkeep-scheduler", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def loop(self) -> None:
        while not self.stop_event.is_set():
            with self.lock, closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT * FROM tasks WHERE status='scheduled' AND run_at<=? "
                    "ORDER BY run_at LIMIT 1",
                    (datetime.now(UTC).isoformat(),),
                ).fetchone()
                if row:
                    db.execute(
                        "UPDATE tasks SET status='running' WHERE id=? AND status='scheduled'",
                        (row["id"],),
                    )
            if row:
                try:
                    self.execute(dict(row))
                except Exception:  # noqa: BLE001  # worker loop must mark task failed and survive
                    with self.lock, closing(self.connect()) as db, db:
                        db.execute(
                            "UPDATE tasks SET status='failed', result=? WHERE id=?",
                            ("Unexpected failure executing the task.", row["id"]),
                        )
            else:
                self.stop_event.wait(5)

    def execute(self, task: dict[str, Any]) -> None:
        binary = find_agent_executable(task["agent"])
        if not binary:
            output, status = "Agent executable not found.", "failed"
        elif os.name == "nt" and binary.suffix.lower() in (".cmd", ".bat"):
            output, status = "Use a native executable for this agent.", "failed"
        elif task["native_id"] and task["native_id"].startswith("-"):
            output, status = "Invalid conversation ID.", "failed"
        else:
            output, status = self._run_task(task, binary)
        output = str(self.services.redactor.redact(output).text)
        with self.lock, closing(self.connect()) as db, db:
            db.execute(
                "UPDATE tasks SET status=?, result=? WHERE id=?", (status, output, task["id"])
            )

    def _run_task(self, task: dict[str, Any], binary: Path) -> tuple[str, str]:
        args = _build_agent_cmd(task, binary)
        try:
            result = subprocess.run(  # noqa: S603  # binary comes from find_agent_executable, no shell
                args,
                check=False,
                input=task["prompt"] if task["agent"] != "antigravity" else "",
                cwd=task["cwd"],
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=TASK_TIMEOUT_S,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"Execution failed: {type(exc).__name__}.", "failed"
        stdout = _extract_codex_stdout(result.stdout) if task["agent"] == "codex" else result.stdout
        output = (stdout + "\n" + result.stderr)[-MAX_OUTPUT_CHARS:]
        return output, ("completed" if result.returncode == 0 else "failed")
