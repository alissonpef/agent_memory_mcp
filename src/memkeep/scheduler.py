"""Persistent one-shot agent tasks, executed by the local daemon."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import threading
import uuid
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from memkeep.agent_catalog import AGENT_NAMES, PERMISSION_ARGS, agent_models
from memkeep.agent_commands import find_agent_executable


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
                "UPDATE tasks SET status='interrompida', result=? WHERE status='executando'",
                ("O serviço reiniciou. Confira a conversa antes de tentar novamente.",),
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

    def create(
        self,
        session_id: str,
        prompt: str,
        model: str,
        effort: str,
        when: str,
        permission: str = "default",
        project: str = "",
        selected_agent: str = "",
    ) -> None:
        if self.services.settings.privacy.offline:
            raise ValueError("O modo offline está ativo; agentes remotos não podem ser executados.")
        if not prompt.strip() or len(prompt) > 30000:
            raise ValueError("Escreva um prompt de até 30.000 caracteres.")
        if self.services.redactor.redact(prompt).findings:
            raise ValueError("O prompt parece conter um segredo. Remova-o antes de agendar.")
        if len(model) > 120 or model.startswith("-") or any(c in model for c in "\r\n\x00"):
            raise ValueError("Nome de modelo inválido.")
        try:
            scheduled = datetime.fromisoformat(when)
            if scheduled.tzinfo is None:
                scheduled = scheduled.astimezone()
            scheduled = scheduled.astimezone(UTC)
        except ValueError as exc:
            raise ValueError("Horário inválido.") from exc
        if scheduled <= datetime.now(UTC):
            raise ValueError("Escolha um horário futuro.")
        if session_id == "__new__":
            if not project.startswith("repo:") or selected_agent not in AGENT_NAMES:
                raise ValueError("Escolha um projeto e um agente para iniciar uma conversa.")
            repo = self.services.db.query_one(
                "SELECT root_path, name FROM repos WHERE repo_id=?", (project[5:],)
            )
            row = (
                {
                    "native_session_id": "",
                    "agent": selected_agent,
                    "cwd": repo["root_path"],
                    "title": "Nova conversa",
                    "root_path": repo["root_path"],
                }
                if repo
                else None
            )
            session_id = ""
        else:
            row = self.services.db.query_one(
                "SELECT s.native_session_id, s.agent, s.cwd, s.title, r.root_path "
                "FROM sessions s LEFT JOIN repos r ON r.repo_id=s.repo_id "
                "WHERE s.session_id=? AND s.tombstoned=0 AND s.is_sidechain=0 "
                "AND s.format_version != 'placeholder' AND s.parent_session_id IS NULL",
                (session_id,),
            )
        if not row or row["agent"] not in AGENT_NAMES:
            raise ValueError("Escolha uma conversa válida do Codex, Claude ou Antigravity.")
        agent = row["agent"]
        if permission != "default" and permission not in PERMISSION_ARGS[agent]:
            raise ValueError(
                "Este modo de permissão não está disponível para o agente selecionado."
            )
        cwd = row["cwd"] or row["root_path"]
        if not cwd or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
            raise ValueError("O diretório desta conversa não está disponível nesta máquina.")
        executable = find_agent_executable(agent)
        if not executable:
            raise ValueError(
                "O executável deste agente não foi encontrado. Instale a CLI e reinicie o Memkeep."
            )
        if os.name == "nt" and executable.suffix.lower() in (".cmd", ".bat"):
            raise ValueError(
                "Este agente precisa de um executável nativo (.exe), não um script .cmd."
            )
        model = model.strip()
        if model or effort:
            choice = next((entry for entry in agent_models(agent) if entry["value"] == model), None)
            if choice is None:
                raise ValueError("Escolha um modelo da lista deste agente ou use o modelo padrão.")
            if effort and effort not in choice["efforts"]:
                raise ValueError(
                    "Este nível de esforço não está disponível para o modelo escolhido."
                )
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
                    effort,
                    prompt,
                    scheduled.isoformat(),
                    "agendada",
                    "",
                    datetime.now(UTC).isoformat(),
                    permission,
                ),
            )

    def cancel(self, task_id: str) -> None:
        with self.lock, closing(self.connect()) as db, db:
            db.execute(
                "UPDATE tasks SET status='cancelada' WHERE id=? AND status='agendada'", (task_id,)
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
                    "SELECT * FROM tasks WHERE status='agendada' AND run_at<=? "
                    "ORDER BY run_at LIMIT 1",
                    (datetime.now(UTC).isoformat(),),
                ).fetchone()
                if row:
                    db.execute(
                        "UPDATE tasks SET status='executando' WHERE id=? AND status='agendada'",
                        (row["id"],),
                    )
            if row:
                try:
                    self.execute(dict(row))
                except Exception:
                    with self.lock, closing(self.connect()) as db, db:
                        db.execute(
                            "UPDATE tasks SET status='falhou', result=? WHERE id=?",
                            ("Falha inesperada ao executar a tarefa.", row["id"]),
                        )
            else:
                self.stop_event.wait(5)

    def execute(self, task: dict[str, Any]) -> None:
        try:
            binary = find_agent_executable(task["agent"])
            if not binary:
                raise RuntimeError("Executável do agente não encontrado.")
            if os.name == "nt" and binary.suffix.lower() in (".cmd", ".bat"):
                raise RuntimeError("Use um executável nativo para este agente.")
            model, effort, native = task["model"], task["effort"], task["native_id"]
            if native and native.startswith("-"):
                raise RuntimeError("O ID da conversa é inválido.")
            permission = task.get("permission", "default")
            permission_args = PERMISSION_ARGS[task["agent"]].get(permission, [])
            if task["agent"] == "codex":
                args = [str(binary), "exec", *permission_args]
                if native:
                    args += ["resume", native]
                args += ["--json"]
                if model:
                    args += ["--model", model]
                if effort:
                    args += ["-c", f'model_reasoning_effort="{effort}"']
                args += ["-"]
            elif task["agent"] == "claude_code":
                args = [str(binary), "-p", "--output-format", "text"]
                if native:
                    args += ["--resume", native]
                args += permission_args
                if model:
                    args += ["--model", model]
                if effort:
                    args += ["--effort", effort]
            else:
                args = [str(binary)]
                if native:
                    args += ["--conversation", native]
                args += [*permission_args, "--disable-slash-commands", "--print=" + task["prompt"]]
                if model:
                    args += ["--model", model]
                if effort:
                    args += ["--effort", effort]
            result = subprocess.run(
                args,
                input=task["prompt"] if task["agent"] != "antigravity" else "",
                cwd=task["cwd"],
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=7200,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            stdout = result.stdout
            if task["agent"] == "codex":
                messages = []
                for line in stdout.splitlines():
                    try:
                        event = json.loads(line)
                        item = event.get("item", {})
                        if (
                            event.get("type") == "item.completed"
                            and item.get("type") == "agent_message"
                        ):
                            messages.append(item.get("text", ""))
                    except (ValueError, AttributeError):
                        continue
                if messages:
                    stdout = "\n\n".join(messages)
            output = (stdout + "\n" + result.stderr)[-100000:]
            status = "concluída" if result.returncode == 0 else "falhou"
        except RuntimeError as exc:
            output, status = str(exc), "falhou"
        except (OSError, subprocess.TimeoutExpired) as exc:
            output, status = f"Falha ao executar: {type(exc).__name__}.", "falhou"
        output = str(self.services.redactor.redact(output).text)
        with self.lock, closing(self.connect()) as db, db:
            db.execute(
                "UPDATE tasks SET status=?, result=? WHERE id=?", (status, output, task["id"])
            )
