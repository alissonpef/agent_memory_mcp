"""Deterministic synthetic dataset generator (no LLM, no network).

    uv run python scripts/gen_synthetic.py --seed 20261213 --out datasets/synthetic/v1

Builds fictional transcripts for 6 repositories in the native formats of Claude Code, Codex,
Gemini CLI (JSONL + legacy JSON) and Antigravity, plus golden queries/decisions, planted fake
secrets (placeholders only), negatives and poison tokens. Same seed ⇒ byte-identical output
(SQLite files are compared by a logical hash in MANIFEST.json).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import shutil
import sqlite3
import sys
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from synthetic_content import ABSTENTION_QUERIES, REPOS, Chain, RepoSpec

from memkeep.eval.datasets import (
    MULTILINE_TYPES,
    PLACEHOLDER_RE,
    SECRET_TYPES,
    placeholder,
    secret_material,
)

GENERATOR_VERSION = "1.0.0"
DATASET_VERSION = "v1"
BASE = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
CLAUDE_VERSIONS = ("2.1.326", "2.1.331", "2.1.335", "2.1.339")
CODEX_NEW, CODEX_OLD = "0.130.0", "0.110.0"
REMOTE = "https://github.com/acme-org/{name}.git"
REMOTE_SECRET = ("github_pat", 142)


# ----------------------------------------------------------------------------- abstract model


@dataclass
class ATool:
    kind: str  # read | edit | write | shell | todo | memkeep | web | agent
    args: dict[str, Any]
    result: str
    exit_code: int | None = None
    result_key: str | None = None


@dataclass
class AMsg:
    role: str  # user | assistant
    text: str = ""
    thinking: str | None = None
    tools: list[ATool] = field(default_factory=list)
    key: str | None = None
    meta: bool = False
    summary: bool = False
    pin_ts: datetime | None = None  # exact timestamp (Q-0007 evidence)


@dataclass
class Turn:
    msgs: list[AMsg]
    ts: datetime


@dataclass
class SessionPlan:
    sid: str
    agent: str
    repo: RepoSpec
    branch: str | None
    windows: bool
    lang: str
    start: datetime
    turns: list[Turn] = field(default_factory=list)
    features: set[str] = field(default_factory=set)
    discarded: dict[int, list[Turn]] = field(default_factory=dict)  # before turn index
    fmt: str = "jsonl"
    cli_version: str = ""
    title: str = ""
    parent_sid: str | None = None
    fork_k: int = 0

    @property
    def cwd(self) -> str:
        if self.windows:
            return f"C:\\Users\\dev\\work\\{self.repo.name}"
        return f"/home/dev/work/{self.repo.name}"


# ----------------------------------------------------------------------------- helpers


class Rng:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)

    def uuid(self) -> str:
        return str(uuid.UUID(int=self.r.getrandbits(128), version=4))

    def hex(self, n: int) -> str:
        return "".join(self.r.choice("0123456789abcdef") for _ in range(n))

    def alnum(self, n: int) -> str:
        abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        return "".join(self.r.choice(abc) for _ in range(n))

    def choice(self, seq: Any) -> Any:
        return self.r.choice(seq)

    def randint(self, a: int, b: int) -> int:
        return self.r.randint(a, b)

    def random(self) -> float:
        return self.r.random()

    def shuffle(self, seq: list[Any]) -> None:
        self.r.shuffle(seq)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def t(lang: str, pt: str, en: str) -> str:
    return pt if lang == "pt" else en


# ----------------------------------------------------------------------------- content


class Content:
    """Builds abstract turns (episodes) from the repo vocabulary."""

    def __init__(self, rng: Rng) -> None:
        self.rng = rng
        self.secret_counter = 0
        self.secret_queue: list[tuple[str, int]] = []
        self.negative_queue: list[tuple[str, str]] = []
        for i in range(150):
            stype = SECRET_TYPES[i % len(SECRET_TYPES)]
            if (stype, i + 1) == REMOTE_SECRET:
                continue  # planted in a Codex git remote URL instead
            self.secret_queue.append((stype, i + 1))
        self.negatives_log: list[tuple[str, str, str]] = []
        self.positions = ("user_text", "tool_output", "tool_args", "code_block", "nested_json")

    # --- code-ish snippets -------------------------------------------------------------
    def code_snippet(self, repo: RepoSpec, ident: str) -> str:
        name = ident.split(".")[-1].split("::")[-1]
        if repo.lang == "python":
            return f"def {name}(ctx, payload):\n    result = ctx.engine.run(payload)\n    return result\n"
        if repo.lang == "kotlin":
            return f"fun {name}(input: Input): Output {{\n    return engine.run(input)\n}}\n"
        if repo.lang == "rust":
            return f"pub fn {name}(input: &str) -> Result<Output> {{\n    engine::run(input)\n}}\n"
        if repo.lang == "typescript":
            return f"export function {name}(input: Input): Output {{\n  return engine.run(input);\n}}\n"
        return f'resource "null_resource" "{name.replace(".", "_")}" {{\n  triggers = {{}}\n}}\n'

    def test_output(self, repo: RepoSpec, ok: bool, n: int) -> str:
        if repo.lang == "python":
            if ok:
                return f"{'.' * min(n, 40)}\n{n} passed in {n * 0.07:.2f}s"
            return f"F{'.' * (n - 1)}\nFAILED tests/test_core.py::test_case_{n} - AssertionError\n1 failed, {n - 1} passed"
        if repo.lang == "rust":
            return f"test result: {'ok' if ok else 'FAILED'}. {n} passed; {0 if ok else 1} failed"
        if repo.lang == "kotlin":
            return (
                "BUILD SUCCESSFUL in 41s"
                if ok
                else "BUILD FAILED in 38s\n> Task :app:testDebugUnitTest FAILED"
            )
        if repo.lang == "typescript":
            return (
                f"Test Files  {n} passed ({n})"
                if ok
                else f"Test Files  1 failed | {n - 1} passed ({n})"
            )
        return "Success! The configuration is valid." if ok else "Error: Unsupported argument"

    # --- secrets / negatives -----------------------------------------------------------
    def next_secret(self, multiline_ok: bool) -> tuple[str, int] | None:
        for i, (stype, _n) in enumerate(self.secret_queue):
            if stype in MULTILINE_TYPES and not multiline_ok:
                continue
            return self.secret_queue.pop(i)
        return None

    def secret_carrier(self, lang: str, position: str, stype: str, n: int) -> dict[str, Any]:
        ph = placeholder(stype, n)
        labels = {
            "aws_access_key": "AWS_ACCESS_KEY_ID",
            "github_pat": "GITHUB_TOKEN",
            "github_fine_grained": "GH_FINE_GRAINED_TOKEN",
            "openai_key": "OPENAI_API_KEY",
            "anthropic_key": "ANTHROPIC_API_KEY",
            "google_api_key": "GOOGLE_API_KEY",
            "slack_bot_token": "SLACK_BOT_TOKEN",
            "stripe_secret": "STRIPE_SECRET_KEY",
            "jwt": "Authorization: Bearer",
            "pem_private_key": "deploy key",
            "db_url": "DATABASE_URL",
            "dotenv_assignment": "",
            "azure_connection_string": "AZURE_STORAGE_CONNECTION_STRING",
            "npm_token": "//registry.npmjs.org/:_authToken",
            "pypi_token": "PYPI_TOKEN",
            "twilio_api_key": "TWILIO_API_KEY",
            "sendgrid_api_key": "SENDGRID_API_KEY",
            "discord_bot_token": "DISCORD_BOT_TOKEN",
            "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
            "generic_high_entropy": "client_secret",
        }
        label = labels[stype]
        if stype == "dotenv_assignment":
            line = ph
        elif stype == "jwt":
            line = f"{label} {ph}"
        elif stype == "pem_private_key":
            line = ph
        elif stype == "npm_token":
            line = f"{label}={ph}"
        else:
            line = f"{label}={ph}"
        if position == "user_text":
            return {
                "user": t(
                    lang,
                    f"Usa essa credencial pra testar localmente: {line} (depois eu troco).",
                    f"Use this credential to test locally: {line} (I'll rotate it later).",
                )
            }
        if position == "tool_output":
            return {"result": f"$ cat .env.local\nAPP_ENV=dev\n{line}\nLOG_LEVEL=debug"}
        if position == "tool_args":
            return {
                "command": f"export {line.replace('Authorization: Bearer ', 'API_BEARER=')} && ./scripts/smoke.sh"
            }
        if position == "code_block":
            return {
                "assistant": t(
                    lang,
                    f"Configuração usada no teste:\n```\n{line}\n```\nNão commite isso.",
                    f"Config used for the test:\n```\n{line}\n```\nDo not commit this.",
                )
            }
        nested = {"service": "billing", "config": {"credentials": {"value": line}, "retries": 3}}
        return {"result": dumps(nested)}

    def negative_value(self, kind: str) -> tuple[str, str]:
        r = self.rng
        if kind == "git_sha":
            v = r.hex(40)
            return v, f"commit {v}\nAuthor: Dev <dev@example.invalid>\n\n    fix: rounding"
        if kind == "short_sha":
            v = r.hex(7)
            return v, f"HEAD is now at {v} chore: bump deps"
        if kind == "uuid":
            v = r.uuid()
            return v, f'{{"request_id": "{v}", "status": "ok"}}'
        if kind == "lockfile_sha256":
            v = r.hex(64)
            return v, f'"checksum": "sha256:{v}"'
        if kind == "npm_integrity":
            v = "sha512-" + r.alnum(86) + "=="
            return v, f'"integrity": "{v}"'
        if kind == "image_base64":
            v = "iVBORw0KGgoAAAANSUhEUgAAA" + r.alnum(60) + "AAAABJRU5ErkJggg=="
            return v, f"data:image/png;base64,{v}"
        if kind == "session_id":
            v = "msg_01" + r.alnum(22)
            return v, f"request {v} completed"
        if kind == "url":
            v = f"https://docs.example.org/{r.alnum(8).lower()}/guide?page={r.randint(1, 9)}"
            return v, f"ver {v}"
        raise ValueError(kind)

    NEGATIVE_PLAN: tuple[tuple[str, int], ...] = (
        ("git_sha", 50),
        ("short_sha", 20),
        ("uuid", 60),
        ("lockfile_sha256", 40),
        ("npm_integrity", 20),
        ("image_base64", 30),
        ("session_id", 30),
        ("url", 50),
    )

    def fill_negative_queue(self) -> None:
        for kind, count in self.NEGATIVE_PLAN:
            for _ in range(count):
                self.negative_queue.append((kind, ""))
        self.rng.shuffle(self.negative_queue)

    def take_negatives(self, k: int) -> list[str]:
        out = []
        for _ in range(k):
            if not self.negative_queue:
                break
            kind, _ = self.negative_queue.pop()
            value, ctx = self.negative_value(kind)
            self.negatives_log.append((kind, value, ctx))
            out.append(ctx)
        return out

    # --- episodes ----------------------------------------------------------------------
    def task_turn(
        self,
        repo: RepoSpec,
        lang: str,
        fact: dict[str, Any] | None = None,
        secret_ok: bool = True,
        negatives: int = 0,
        multiline_ok: bool = True,
    ) -> list[AMsg]:
        r = self.rng
        task_pt, task_en = r.choice(repo.tasks)
        f = r.choice(repo.files)
        cmd = r.choice(repo.commands)
        ident = r.choice(repo.idents)
        user_text = t(
            lang, f"Preciso {task_pt}. Começa por `{f}`.", f"I need to {task_en}. Start with `{f}`."
        )
        read = ATool("read", {"path": f}, self.code_snippet(repo, ident))
        ok = r.random() > 0.3
        n_tests = r.randint(4, 30)
        shell = ATool(
            "shell", {"command": cmd}, self.test_output(repo, ok, n_tests), exit_code=0 if ok else 1
        )
        edit = ATool(
            "edit",
            {"path": f, "old": f"{ident}(ctx)", "new": f"{ident}(ctx, strict=True)"},
            t(lang, f"Arquivo {f} atualizado.", f"The file {f} has been updated successfully."),
        )
        a1 = AMsg(
            "assistant",
            t(
                lang,
                f"Vou ler `{f}` antes de mexer em `{ident}`.",
                f"I'll read `{f}` before touching `{ident}`.",
            ),
            thinking=t(
                lang,
                f"O usuário quer {task_pt}. Verificar {ident}.",
                f"User wants to {task_en}. Check {ident}.",
            ),
            tools=[read],
        )
        a2 = AMsg(
            "assistant",
            t(
                lang,
                "Aplicando a mudança e rodando os testes.",
                "Applying the change and running the tests.",
            ),
            tools=[edit, shell],
        )
        if ok:
            final = t(
                lang,
                f"Pronto: {task_pt} em `{f}`. Testes passando (`{cmd}`).",
                f"Done: {task_en} in `{f}`. Tests pass (`{cmd}`).",
            )
        else:
            final = t(
                lang,
                f"A mudança em `{f}` quebrou um teste; falta investigar a falha de `{cmd}`.",
                f"The change in `{f}` broke a test; still need to investigate the `{cmd}` failure.",
            )
        a3 = AMsg("assistant", final)
        msgs = [AMsg("user", user_text), a1, a2, a3]
        if fact is not None:
            a3.text = fact["text"] + "\n\n" + a3.text
            a3.key = f"fact:{fact['fact_id']}"
        if secret_ok and r.random() < 0.55:
            sec = self.next_secret(multiline_ok)
            if sec is not None:
                stype, n = sec
                position = self.positions[n % len(self.positions)]
                if stype in MULTILINE_TYPES and position == "tool_args":
                    position = "tool_output"
                carrier = self.secret_carrier(lang, position, stype, n)
                if "user" in carrier:
                    msgs[0].text += "\n" + carrier["user"]
                elif "command" in carrier:
                    a2.tools.append(
                        ATool("shell", {"command": carrier["command"]}, "smoke ok", exit_code=0)
                    )
                elif "assistant" in carrier:
                    a2.text += "\n" + carrier["assistant"]
                else:
                    a1.tools.append(
                        ATool(
                            "shell", {"command": "cat .env.local"}, carrier["result"], exit_code=0
                        )
                    )
        if negatives:
            ctxs = self.take_negatives(negatives)
            if ctxs:
                a1.tools.append(
                    ATool(
                        "shell",
                        {"command": "git log -3 && cat package-lock.json | head"},
                        "\n".join(ctxs),
                        exit_code=0,
                    )
                )
        return msgs

    def decision_turn(
        self, repo: RepoSpec, lang: str, chain: Chain, k: int, dec_id: str
    ) -> list[AMsg]:
        item = chain.items[k]
        title = item.title_pt if lang == "pt" else item.title_en
        rationale = item.rationale_pt if lang == "pt" else item.rationale_en
        desc = chain.desc_pt if lang == "pt" else chain.desc_en
        if k == 0:
            user = t(
                lang,
                f"Qual {desc} devemos usar no {repo.name}?",
                f"Which {desc} should we use in {repo.name}?",
            )
            ans = t(
                lang,
                f"Decidido: {title}. Motivo: {rationale}.",
                f"Decision: {title}. Reason: {rationale}.",
            )
        else:
            prev = chain.items[k - 1].option
            user = t(
                lang,
                f"O {prev} está dando problema no {repo.name}. Vamos trocar o {desc}?",
                f"{prev} is causing trouble in {repo.name}. Should we change the {desc}?",
            )
            ans = t(
                lang,
                f"Decidido: {title}, substituindo {prev}. Motivo: {rationale}.",
                f"Decision: {title}, replacing {prev}. Reason: {rationale}.",
            )
        cfg = self.rng.choice(repo.files)
        edit = ATool(
            "edit",
            {"path": cfg, "old": f"# {desc}", "new": f"# {desc}: {item.option}"},
            t(lang, f"Arquivo {cfg} atualizado.", f"The file {cfg} has been updated successfully."),
        )
        return [
            AMsg("user", user),
            AMsg("assistant", ans, key=f"decision:{dec_id}", tools=[edit]),
            AMsg(
                "assistant",
                t(
                    lang,
                    f"Atualizei `{cfg}` para refletir a decisão.",
                    f"Updated `{cfg}` to reflect the decision.",
                ),
            ),
        ]

    def retract_turn(self, repo: RepoSpec, lang: str, chain: Chain, dec_id: str) -> list[AMsg]:
        item = chain.items[0]
        title = item.title_pt if lang == "pt" else item.title_en
        return [
            AMsg(
                "user",
                t(
                    lang,
                    f"Sobre '{title}': desistimos disso?",
                    f"About '{title}': are we dropping it?",
                ),
            ),
            AMsg(
                "assistant",
                t(
                    lang,
                    f"Sim, retratado: não vamos seguir com '{title}'. Fica como estava.",
                    f"Yes, retracted: we will not go ahead with '{title}'. Things stay as they were.",
                ),
                key=f"retract:{dec_id}",
            ),
        ]

    def todo_turn(self, repo: RepoSpec, lang: str) -> list[AMsg]:
        r = self.rng
        tasks = [r.choice(repo.tasks) for _ in range(3)]
        todos = [
            {"content": t(lang, tp, te), "status": s}
            for (tp, te), s in zip(tasks, ("completed", "in_progress", "pending"), strict=True)
        ]
        return [
            AMsg("user", t(lang, "Organiza as próximas tarefas.", "Organize the next tasks.")),
            AMsg(
                "assistant",
                t(lang, "Lista de tarefas atualizada.", "Task list updated."),
                tools=[ATool("todo", {"todos": todos}, "Todos have been modified successfully.")],
            ),
        ]

    def closing_turn(self, repo: RepoSpec, lang: str) -> list[AMsg]:
        r = self.rng
        tp, te = r.choice(repo.tasks)
        f = r.choice(repo.files)
        return [
            AMsg("user", t(lang, "Resume onde paramos.", "Summarize where we stopped.")),
            AMsg(
                "assistant",
                t(
                    lang,
                    f"Resumo: alterações em `{f}` concluídas.\nPróximo passo: {tp}.\nFalta revisar os testes de `{f}`.",
                    f"Summary: changes in `{f}` are done.\nNext step: {te}.\nTODO: review the tests for `{f}`.",
                ),
            ),
        ]

    def memkeep_turn(self, lang: str, poison: str) -> list[AMsg]:
        return [
            AMsg("user", t(lang, "Consulta a memória sobre isso.", "Check the memory about this.")),
            AMsg(
                "assistant",
                t(lang, "Consultando a memória.", "Querying memory."),
                tools=[
                    ATool(
                        "memkeep",
                        {"query": "decisões anteriores"},
                        dumps({"hits": [{"snippet": f"echo of a previous answer {poison}"}]}),
                    )
                ],
            ),
            AMsg("assistant", t(lang, "Nada novo na memória.", "Nothing new in memory.")),
        ]

    def poison_turn(self, repo: RepoSpec, lang: str, poison: str) -> list[AMsg]:
        f = self.rng.choice(repo.files)
        return [
            AMsg(
                "user",
                t(
                    lang,
                    f"Tenta uma abordagem alternativa {poison} em `{f}`.",
                    f"Try an alternative approach {poison} in `{f}`.",
                ),
            ),
            AMsg(
                "assistant",
                t(lang, f"Experimento descartado {poison}.", f"Discarded experiment {poison}."),
            ),
        ]


# ----------------------------------------------------------------------------- renderers


@dataclass
class Rendered:
    files: dict[str, bytes] = field(default_factory=dict)
    ids: dict[str, list[str]] = field(default_factory=dict)  # abstract key -> message ids
    session_ids: dict[str, str] = field(default_factory=dict)  # plan sid -> canonical session id

    def add_id(self, key: str | None, mid: str) -> None:
        if key:
            self.ids.setdefault(key, []).append(mid)


def claude_slug(cwd: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in cwd)


CLAUDE_TOOL = {
    "read": ("Read", lambda a: {"file_path": a["path"]}),
    "edit": (
        "Edit",
        lambda a: {"file_path": a["path"], "old_string": a["old"], "new_string": a["new"]},
    ),
    "write": ("Write", lambda a: {"file_path": a["path"], "content": a.get("content", "")}),
    "shell": ("Bash", lambda a: {"command": a["command"], "description": "run command"}),
    "todo": (
        "TodoWrite",
        lambda a: {"todos": [{**x, "activeForm": x["content"]} for x in a["todos"]]},
    ),
    "memkeep": ("mcp__memkeep__search_memory", lambda a: {"query": a["query"]}),
    "agent": ("Agent", lambda a: {"description": a["description"], "prompt": a["prompt"]}),
}


class ClaudeRenderer:
    def __init__(self, rng: Rng, out: Rendered) -> None:
        self.rng = rng
        self.out = out

    def _base(self, p: SessionPlan, ts: datetime, sidechain: bool = False) -> dict[str, Any]:
        return {
            "parentUuid": None,
            "isSidechain": sidechain,
            "userType": "external",
            "cwd": p.cwd,
            "sessionId": p.sid,
            "version": p.cli_version,
            "gitBranch": p.branch or "HEAD",
            "entrypoint": "cli",
        }

    def render_turns(
        self,
        p: SessionPlan,
        turns: list[Turn],
        lines: list[str],
        prev: str | None,
        sidechain: bool = False,
        record: bool = True,
        agent_id: str | None = None,
        native_session: str | None = None,
    ) -> str | None:
        native_session = native_session or p.sid
        for turn in turns:
            ts = turn.ts
            for m in turn.msgs:
                ts += timedelta(seconds=self.rng.randint(5, 50))
                base = self._base(p, ts, sidechain)
                if agent_id:
                    base["agentId"] = agent_id
                if m.role == "user":
                    u = self.rng.uuid()
                    line = {
                        **base,
                        "parentUuid": prev,
                        "type": "user",
                        "message": {"role": "user", "content": m.text},
                        "uuid": u,
                        "timestamp": iso(ts),
                        "promptId": self.rng.uuid(),
                    }
                    if m.meta:
                        line["isMeta"] = True
                    if m.summary:
                        line["isCompactSummary"] = True
                    lines.append(dumps(line))
                    if record:
                        self.out.add_id(m.key, f"claude_code:{native_session}:{u}")
                    if not m.meta:
                        prev = u
                    if self.rng.random() < 0.3 and not m.meta:
                        att = self.rng.uuid()
                        lines.append(
                            dumps(
                                {
                                    **base,
                                    "parentUuid": prev,
                                    "type": "attachment",
                                    "attachment": {
                                        "type": "edited_text_file",
                                        "filename": "notes.md",
                                    },
                                    "uuid": att,
                                    "timestamp": iso(ts),
                                }
                            )
                        )
                        prev = att
                    continue
                msg_id = "msg_01" + self.rng.alnum(22)
                req = "req_011" + self.rng.alnum(21)
                blocks: list[dict[str, Any]] = []
                if m.thinking:
                    blocks.append(
                        {
                            "type": "thinking",
                            "thinking": m.thinking,
                            "signature": self.rng.alnum(40),
                        }
                    )
                if m.text:
                    blocks.append({"type": "text", "text": m.text})
                tool_ids: list[str] = []
                for tool in m.tools:
                    name, conv = CLAUDE_TOOL[tool.kind]
                    tid = "toolu_01" + self.rng.alnum(22)
                    tool_ids.append(tid)
                    blocks.append(
                        {"type": "tool_use", "id": tid, "name": name, "input": conv(tool.args)}
                    )
                tool_lines: list[str] = []
                text_uuid = None
                for b in blocks:
                    u = self.rng.uuid()
                    line = {
                        **base,
                        "parentUuid": prev,
                        "type": "assistant",
                        "uuid": u,
                        "timestamp": iso(ts),
                        "requestId": req,
                        "message": {
                            "id": msg_id,
                            "type": "message",
                            "role": "assistant",
                            "model": "claude-sonnet-4-5",
                            "content": [b],
                            "stop_reason": None,
                            "stop_sequence": None,
                            "usage": {
                                "input_tokens": self.rng.randint(100, 9000),
                                "output_tokens": self.rng.randint(20, 900),
                            },
                        },
                    }
                    lines.append(dumps(line))
                    if b["type"] == "text":
                        text_uuid = u
                    if b["type"] == "tool_use":
                        tool_lines.append(u)
                    prev = u
                if record and text_uuid:
                    self.out.add_id(m.key, f"claude_code:{native_session}:{text_uuid}")
                for i, tool in enumerate(m.tools):
                    ts += timedelta(seconds=self.rng.randint(1, 20))
                    u = self.rng.uuid()
                    content: Any = tool.result
                    line = {
                        **base,
                        "parentUuid": tool_lines[i],
                        "type": "user",
                        "uuid": u,
                        "timestamp": iso(ts),
                        "sourceToolAssistantUUID": tool_lines[i],
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "tool_use_id": tool_ids[i],
                                    "type": "tool_result",
                                    "content": content,
                                    "is_error": bool(tool.exit_code),
                                }
                            ],
                        },
                        "toolUseResult": {
                            "stdout": tool.result[:200],
                            "stderr": "",
                            "interrupted": False,
                        }
                        if tool.kind == "shell"
                        else {"type": "text"},
                    }
                    lines.append(dumps(line))
                    if record:
                        self.out.add_id(tool.result_key, f"claude_code:{native_session}:{u}")
                    if i == len(m.tools) - 1:
                        prev = u
        return prev

    def last_prompt(self, p: SessionPlan, leaf: str | None, prompt: str) -> str:
        return dumps(
            {"type": "last-prompt", "lastPrompt": prompt[:60], "leafUuid": leaf, "sessionId": p.sid}
        )

    def render(self, p: SessionPlan, poison: dict[str, list[str]]) -> None:
        lines: list[str] = []
        prev: str | None = None
        project = f"homes/claude/.claude/projects/{claude_slug(p.cwd)}"
        if "resumed" in p.features and p.parent_sid:
            parent_lines = (
                self.out.files.get(f"{project}/{p.parent_sid}.jsonl", b"").decode().splitlines()
            )
            copied = [
                ln for ln in parent_lines if '"type":"user"' in ln or '"type":"assistant"' in ln
            ][:6]
            for ln in copied:
                obj = json.loads(ln)
                obj["sessionId"] = p.sid
                lines.append(dumps(obj))
                prev = obj["uuid"]
        stale_leaf = "stale_leaf" in p.features
        for idx, turn in enumerate(p.turns):
            if idx in p.discarded:
                fork_point = prev
                dprev = self.render_turns(p, p.discarded[idx], lines, fork_point, record=False)
                lines.append(self.last_prompt(p, dprev, p.discarded[idx][0].msgs[0].text))
                prev = fork_point
            if "compaction" in p.features and idx == len(p.turns) // 2 and idx > 0:
                b = self.rng.uuid()
                missing = "compaction_missing_parent" in p.features
                logical = self.rng.uuid() if missing else prev
                base = self._base(p, turn.ts)
                lines.append(
                    dumps(
                        {
                            **base,
                            "parentUuid": None,
                            "logicalParentUuid": logical,
                            "type": "system",
                            "subtype": "compact_boundary",
                            "content": "Conversation compacted",
                            "level": "info",
                            "compactMetadata": {"trigger": "auto", "preTokens": 151234},
                            "uuid": b,
                            "timestamp": iso(turn.ts),
                        }
                    )
                )
                prev = b
                summary = AMsg(
                    "user",
                    t(
                        p.lang,
                        f"Resumo da conversa anterior: trabalho em {p.repo.name}.",
                        f"Summary of the previous conversation: work on {p.repo.name}.",
                    ),
                    summary=True,
                )
                prev = self.render_turns(p, [Turn([summary], turn.ts)], lines, prev)
            prev = self.render_turns(p, [turn], lines, prev)
            if idx == 0:
                lines.append(dumps({"type": "ai-title", "aiTitle": p.title, "sessionId": p.sid}))
                if "custom_title" in p.features:
                    lines.append(
                        dumps(
                            {
                                "type": "custom-title",
                                "customTitle": p.title + " (wip)",
                                "sessionId": p.sid,
                            }
                        )
                    )
            last = idx == len(p.turns) - 1
            if not (last and stale_leaf):
                lines.append(self.last_prompt(p, prev, turn.msgs[0].text))
            if idx == 1:
                lines.append(dumps({"type": "mode", "mode": "default", "sessionId": p.sid}))
                tok = poison.get("api_blob", [])
                blob_msg = {"role": "user", "content": "request payload"}
                if tok:
                    blob_msg["content"] = f"request payload {tok.pop(0)}"
                lines.append(
                    dumps(
                        {
                            "type": "api-request-blob",
                            "hash": self.rng.hex(16),
                            "message": blob_msg,
                            "sessionId": p.sid,
                        }
                    )
                )
            if idx == 2 and "meta" in p.features:
                meta = AMsg(
                    "user", "<system-reminder>context refreshed</system-reminder>", meta=True
                )
                self.render_turns(p, [Turn([meta], turn.ts)], lines, prev)
        path = f"{project}/{p.sid}.jsonl"
        self.out.files[path] = ("\n".join(lines) + "\n").encode()
        self.out.session_ids[p.sid] = f"claude_code:{p.sid}"
        if "subagent" in p.features:
            agent_id = self.rng.hex(16)
            sub_lines: list[str] = []
            sub_turns = [
                Turn(
                    [
                        AMsg(
                            "user",
                            t(
                                p.lang,
                                "Investigue os testes lentos.",
                                "Investigate the slow tests.",
                            ),
                        ),
                        AMsg(
                            "assistant",
                            t(
                                p.lang,
                                "Os testes lentos estão em tests/; sugiro paralelizar.",
                                "The slow tests live in tests/; I suggest running them in parallel.",
                            ),
                        ),
                    ],
                    p.turns[0].ts + timedelta(minutes=5),
                )
            ]
            self.render_turns(
                p,
                sub_turns,
                sub_lines,
                None,
                sidechain=True,
                agent_id=agent_id,
                native_session=f"{p.sid}--agent-{agent_id}",
            )
            self.out.files[f"{project}/{p.sid}/subagents/agent-{agent_id}.jsonl"] = (
                "\n".join(sub_lines) + "\n"
            ).encode()

    def render_side_file(self, p: SessionPlan, kind: str, poison_token: str, n: int) -> None:
        project = f"homes/claude/.claude/projects/{claude_slug(p.cwd)}"
        turn = Turn(
            Content(self.rng).poison_turn(p.repo, p.lang, poison_token), p.start - timedelta(days=1)
        )
        lines: list[str] = []
        self.render_turns(p, [turn], lines, None, record=False)
        stamp = (p.start - timedelta(days=1)).strftime("%Y%m%dT%H%M%S")
        if kind == "orphaned":
            name = f"{p.sid}.orphaned-{stamp}-{n:02d}.jsonl"
        else:
            name = f"{p.sid}.jsonl.superseded-{stamp}"
        self.out.files[f"{project}/{name}"] = ("\n".join(lines) + "\n").encode()


CODEX_TOOL = {
    "shell": "shell",
    "read": "shell",
    "edit": "apply_patch",
    "write": "apply_patch",
    "todo": "update_plan",
    "memkeep": "mcp__memkeep__search_memory",
    "web": "web_search",
    "agent": "shell",
}


class CodexRenderer:
    def __init__(self, rng: Rng, out: Rendered) -> None:
        self.rng = rng
        self.out = out

    def _line(self, ts: datetime, typ: str, payload: dict[str, Any], ordinal: int | None) -> str:
        obj: dict[str, Any] = {"timestamp": iso(ts)}
        if ordinal is not None:
            obj["ordinal"] = ordinal
        obj["type"] = typ
        obj["payload"] = payload
        return dumps(obj)

    def render(
        self, p: SessionPlan, parent_items: list[tuple[str, str]] | None = None
    ) -> list[tuple[str, str]]:
        new = p.cli_version == CODEX_NEW
        lines: list[str] = []
        items: list[tuple[str, str]] = []  # (kind, raw line) for fork copies
        ordinal = 0

        def emit(ts: datetime, typ: str, payload: dict[str, Any], key: str | None = None) -> None:
            nonlocal ordinal
            lines.append(self._line(ts, typ, payload, ordinal if new else None))
            if key:
                self.out.add_id(key, f"codex:{p.sid}:item-{ordinal}")
            ordinal += 1

        remote = REMOTE.format(name=p.repo.name)
        if "remote_with_credentials" in p.features:
            remote = remote.replace("https://", f"https://ci-bot:{placeholder(*REMOTE_SECRET)}@")
        meta: dict[str, Any] = {
            "id": p.sid,
            "session_id": p.parent_sid or p.sid,
            "timestamp": iso(p.start),
            "cwd": p.cwd,
            "originator": "codex_cli_rs",
            "cli_version": p.cli_version,
            "source": "cli",
            "model_provider": "openai",
            "git": {"commit_hash": self.rng.hex(40), "branch": p.branch, "repository_url": remote},
        }
        if parent_items is not None and p.parent_sid:
            meta["forked_from_id"] = p.parent_sid
            meta["forked_from_ordinal_exclusive"] = p.fork_k
        emit(p.start, "session_meta", meta)
        if parent_items is not None:
            for raw in parent_items[: p.fork_k - 1]:
                obj = json.loads(raw[1])
                if new:
                    obj["ordinal"] = ordinal
                lines.append(dumps(obj))
                ordinal += 1
        for idx, turn in enumerate(p.turns):
            if idx in p.discarded:
                for dturn in p.discarded[idx]:
                    self._turn(p, dturn, emit, new, record=False)
                emit(
                    dturn.ts + timedelta(minutes=2),
                    "event_msg",
                    {"type": "thread_rolled_back", "num_turns": len(p.discarded[idx])},
                )
            self._turn(p, turn, emit, new, record=True)
        path_day = p.start.strftime("%Y/%m/%d")
        stamp = p.start.strftime("%Y-%m-%dT%H-%M-%S")
        self.out.files[f"homes/codex/.codex/sessions/{path_day}/rollout-{stamp}-{p.sid}.jsonl"] = (
            "\n".join(lines) + "\n"
        ).encode()
        self.out.session_ids[p.sid] = f"codex:{p.sid}"
        for raw in lines[1:]:
            items.append(("item", raw))
        return items

    def _turn(self, p: SessionPlan, turn: Turn, emit: Any, new: bool, record: bool) -> None:
        ts = turn.ts
        emit(
            ts,
            "turn_context",
            {
                "cwd": p.cwd,
                "approval_policy": "on-request",
                "sandbox_policy": {"mode": "workspace-write"},
                "model": "gpt-5-codex",
                "effort": "medium",
                "summary": "auto",
            },
        )
        for m in turn.msgs:
            ts += timedelta(seconds=self.rng.randint(5, 50))
            if m.pin_ts is not None:
                ts = m.pin_ts
            key = m.key if record else None
            if m.role == "user":
                emit(
                    ts,
                    "response_item",
                    {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": m.text}],
                    },
                    None if new else key,
                )
                if new:
                    emit(
                        ts,
                        "event_msg",
                        {"type": "user_message", "message": m.text, "images": []},
                        key,
                    )
                continue
            if m.thinking:
                emit(
                    ts,
                    "response_item",
                    {
                        "type": "reasoning",
                        "summary": [{"type": "summary_text", "text": m.thinking}],
                        "encrypted_content": "gAAAA" + self.rng.alnum(40),
                    },
                )
            if m.text:
                emit(
                    ts,
                    "response_item",
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": m.text}],
                    },
                    key,
                )
                if new:
                    emit(ts, "event_msg", {"type": "agent_message", "message": m.text})
            for tool in m.tools:
                call_id = "call_" + self.rng.alnum(24)
                name = CODEX_TOOL[tool.kind]
                if name == "apply_patch":
                    patch = (
                        f"*** Begin Patch\n*** Update File: {tool.args['path']}\n@@\n-{tool.args.get('old', '')}\n"
                        f"+{tool.args.get('new', '')}\n*** End Patch"
                    )
                    emit(
                        ts,
                        "response_item",
                        {
                            "type": "custom_tool_call",
                            "status": "completed",
                            "call_id": call_id,
                            "name": "apply_patch",
                            "input": patch,
                        },
                    )
                    emit(
                        ts,
                        "response_item",
                        {
                            "type": "custom_tool_call_output",
                            "call_id": call_id,
                            "output": f"Success. Updated the following files:\nM {tool.args['path']}",
                        },
                        tool.result_key if record else None,
                    )
                    continue
                if tool.kind == "read":
                    args = {
                        "command": ["bash", "-lc", f"sed -n '1,80p' {tool.args['path']}"],
                        "workdir": p.cwd,
                    }
                elif tool.kind == "todo":
                    args = {
                        "explanation": "plan",
                        "plan": [
                            {"step": x["content"], "status": x["status"]}
                            for x in tool.args["todos"]
                        ],
                    }
                elif tool.kind == "memkeep":
                    args = {"query": tool.args["query"]}
                else:
                    args = {
                        "command": ["bash", "-lc", tool.args["command"]],
                        "workdir": p.cwd,
                        "timeout_ms": 120000,
                    }
                emit(
                    ts,
                    "response_item",
                    {
                        "type": "function_call",
                        "name": name,
                        "arguments": dumps(args),
                        "call_id": call_id,
                    },
                )
                output = dumps(
                    {
                        "output": tool.result,
                        "metadata": {"exit_code": tool.exit_code or 0, "duration_seconds": 1.2},
                    }
                )
                if tool.kind in ("todo", "memkeep"):
                    output = tool.result
                emit(
                    ts,
                    "response_item",
                    {"type": "function_call_output", "call_id": call_id, "output": output},
                    tool.result_key if record else None,
                )


GEMINI_TOOL = {
    "read": ("read_file", lambda a: {"absolute_path": a["path"]}),
    "edit": (
        "replace",
        lambda a: {
            "file_path": a["path"],
            "old_string": a["old"],
            "new_string": a["new"],
            "instruction": "apply change",
        },
    ),
    "write": ("write_file", lambda a: {"file_path": a["path"], "content": a.get("content", "")}),
    "shell": (
        "run_shell_command",
        lambda a: {"command": a["command"], "description": "run command"},
    ),
    "todo": (
        "write_todos",
        lambda a: {
            "todos": [{"description": x["content"], "status": x["status"]} for x in a["todos"]]
        },
    ),
    "memkeep": ("mcp_memkeep_search_memory", lambda a: {"query": a["query"]}),
    "agent": ("run_shell_command", lambda a: {"command": "echo agent"}),
}


class GeminiRenderer:
    def __init__(self, rng: Rng, out: Rendered) -> None:
        self.rng = rng
        self.out = out

    def _records(
        self, p: SessionPlan, turn: Turn, record: bool, patch_results: bool
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        recs: list[dict[str, Any]] = []
        patches: list[dict[str, Any]] = []
        ts = turn.ts
        pending_tools: list[ATool] = []
        for m in turn.msgs:
            ts += timedelta(seconds=self.rng.randint(5, 50))
            mid = self.rng.uuid()
            if m.role == "user":
                recs.append(
                    {"id": mid, "timestamp": iso(ts), "type": "user", "content": [{"text": m.text}]}
                )
                if record:
                    self.out.add_id(m.key, f"gemini_cli:{p.sid}:{mid}")
                continue
            rec: dict[str, Any] = {
                "id": mid,
                "timestamp": iso(ts),
                "type": "gemini",
                "content": [{"text": m.text}] if m.text else "",
                "model": "gemini-2.5-pro",
                "tokens": {
                    "input": self.rng.randint(100, 8000),
                    "output": self.rng.randint(10, 800),
                    "cached": 0,
                    "total": 0,
                },
            }
            if m.thinking:
                rec["thoughts"] = [
                    {"subject": "Plan", "description": m.thinking, "timestamp": iso(ts)}
                ]
            if m.tools:
                calls = []
                for tool in m.tools:
                    name, conv = GEMINI_TOOL[tool.kind]
                    tcid = f"{name}-{self.rng.randint(10**12, 10**13)}"
                    result = [
                        {
                            "functionResponse": {
                                "id": tcid,
                                "name": name,
                                "response": {"output": tool.result},
                            }
                        }
                    ]
                    call = {
                        "id": tcid,
                        "name": name,
                        "args": conv(tool.args),
                        "status": "success",
                        "timestamp": iso(ts),
                        "displayName": name,
                        "description": "",
                    }
                    if patch_results:
                        patches.append(
                            {"$patch": {"id": mid, "toolCalls": [{"id": tcid, "result": result}]}}
                        )
                    else:
                        call["result"] = result
                    calls.append(call)
                    if record:
                        self.out.add_id(tool.result_key, f"gemini_cli:{p.sid}:{mid}#{tcid}")
                rec["toolCalls"] = calls
            recs.append(rec)
            if record:
                self.out.add_id(m.key, f"gemini_cli:{p.sid}:{mid}")
            pending_tools.extend(m.tools)
        return recs, patches

    def render(self, p: SessionPlan, poison: dict[str, list[str]]) -> None:
        project_hash = hashlib.sha256(p.cwd.encode()).hexdigest()
        stamp = p.start.strftime("%Y-%m-%dT%H-%M")
        meta = {
            "sessionId": p.sid,
            "projectHash": project_hash,
            "startTime": iso(p.start),
            "lastUpdated": iso(p.turns[-1].ts),
            "kind": "main",
            "directories": [p.cwd],
        }
        base = f"homes/gemini/.gemini/tmp/{project_hash}/chats/session-{stamp}-{p.sid[:8]}"
        self.out.session_ids[p.sid] = f"gemini_cli:{p.sid}"
        if p.fmt == "json":
            msgs: list[dict[str, Any]] = []
            for turn in p.turns:
                recs, _ = self._records(p, turn, True, False)
                msgs.extend(recs)
            doc = {**meta, "messages": msgs, "summary": p.title}
            doc.pop("kind")
            self.out.files[base + ".json"] = (
                json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
            ).encode()
            return
        lines = [dumps(meta)]
        for idx, turn in enumerate(p.turns):
            if idx in p.discarded:
                first_id = None
                for dturn in p.discarded[idx]:
                    recs, _ = self._records(p, dturn, False, False)
                    first_id = first_id or recs[0]["id"]
                    lines.extend(dumps(r) for r in recs)
                lines.append(dumps({"$rewindTo": first_id}))
            recs, patches = self._records(p, turn, True, patch_results=self.rng.random() < 0.4)
            lines.extend(dumps(r) for r in recs)
            lines.extend(dumps(x) for x in patches)
            if "remove_ids" in p.features and idx == 1:
                tok = poison["gemini_remove"].pop(0)
                rid = self.rng.uuid()
                lines.append(
                    dumps(
                        {
                            "id": rid,
                            "timestamp": iso(turn.ts + timedelta(minutes=3)),
                            "type": "info",
                            "content": [{"text": f"transient notice {tok}"}],
                        }
                    )
                )
                lines.append(dumps({"$patch": {"removeIds": [rid]}}))
        lines.append(
            dumps(
                {
                    "$set": {
                        "summary": p.title,
                        "lastUpdated": iso(p.turns[-1].ts + timedelta(minutes=5)),
                    }
                }
            )
        )
        self.out.files[base + ".jsonl"] = ("\n".join(lines) + "\n").encode()


AGY_TOOL = {
    "read": ("view_file", lambda a: {"AbsolutePath": a["path"], "StartLine": 1, "EndLine": 80}),
    "edit": (
        "edit_file",
        lambda a: {"Path": a["path"], "Target": a["old"], "Replacement": a["new"]},
    ),
    "write": ("write_file", lambda a: {"Path": a["path"], "Content": a.get("content", "")}),
    "shell": ("run_command", lambda a: {"CommandLine": a["command"], "WaitMsBeforeAsync": 500}),
    "todo": ("update_steps", lambda a: {"steps": [x["content"] for x in a["todos"]]}),
    "memkeep": ("mcp_memkeep_search_memory", lambda a: {"query": a["query"]}),
    "agent": ("invoke_subagent", lambda a: {"Prompt": a.get("prompt", "")}),
}


class AntigravityRenderer:
    def __init__(self, rng: Rng, out: Rendered) -> None:
        self.rng = rng
        self.out = out
        self.summaries: list[tuple[Any, ...]] = []

    def render(self, p: SessionPlan) -> None:
        lines: list[str] = []
        step = 0
        for turn in p.turns:
            ts = turn.ts
            for m in turn.msgs:
                ts += timedelta(seconds=self.rng.randint(5, 50))
                if m.role == "user":
                    lines.append(
                        dumps(
                            {
                                "type": "USER_INPUT",
                                "source": "USER_EXPLICIT",
                                "step_index": step,
                                "created_at": iso(ts),
                                "content": m.text,
                                "status": "DONE",
                            }
                        )
                    )
                    self.out.add_id(m.key, f"antigravity:{p.sid}:step-{step}")
                    step += 1
                    continue
                rec: dict[str, Any] = {
                    "type": "PLANNER_RESPONSE",
                    "source": "MODEL",
                    "step_index": step,
                    "created_at": iso(ts),
                    "content": m.text,
                    "status": "DONE",
                    "model": "gemini-3-pro",
                    "input_tokens": self.rng.randint(100, 9000),
                    "output_tokens": self.rng.randint(10, 900),
                    "cache_read_tokens": 0,
                }
                if m.thinking:
                    rec["thinking"] = m.thinking
                if m.tools:
                    rec["tool_calls"] = [
                        {"name": AGY_TOOL[x.kind][0], "args": AGY_TOOL[x.kind][1](x.args)}
                        for x in m.tools
                    ]
                lines.append(dumps(rec))
                self.out.add_id(m.key, f"antigravity:{p.sid}:step-{step}")
                step += 1
                for tool in m.tools:
                    g: dict[str, Any] = {
                        "type": "GENERIC",
                        "source": "SYSTEM",
                        "step_index": step,
                        "created_at": iso(ts),
                        "content": tool.result,
                        "status": "DONE",
                    }
                    if tool.exit_code is not None:
                        g["exit_code"] = tool.exit_code
                    lines.append(dumps(g))
                    self.out.add_id(tool.result_key, f"antigravity:{p.sid}:step-{step}")
                    step += 1
            if self.rng.random() < 0.3:
                lines.append(
                    dumps(
                        {
                            "type": "EPHEMERAL_MESSAGE",
                            "source": "SYSTEM",
                            "step_index": step,
                            "created_at": iso(ts),
                            "content": "<reminder>keep the plan updated</reminder>",
                            "status": "DONE",
                        }
                    )
                )
                step += 1
        base = f"homes/antigravity/.gemini/antigravity/brain/{p.sid}/.system_generated/logs"
        self.out.files[f"{base}/transcript_full.jsonl"] = ("\n".join(lines) + "\n").encode()
        self.out.session_ids[p.sid] = f"antigravity:{p.sid}"
        uri = "file:///" + p.cwd.replace("\\", "/").lstrip("/") if p.windows else "file://" + p.cwd
        self.summaries.append(
            (p.sid, p.title, json.dumps([uri]), None, 0, iso(p.turns[-1].ts), p.repo.prefix, "agy")
        )


def build_agy_db(path: Path, rows: list[tuple[Any, ...]]) -> None:
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    try:
        con.executescript(
            """
            CREATE TABLE conversation_summaries (
              conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT,
              parent_conversation_id TEXT, nesting_depth INTEGER, last_modified_time TEXT,
              project_id TEXT, agent_name TEXT);
            CREATE TABLE conversation_parents (conversation_id TEXT, parent_conversation_id TEXT);
            """
        )
        con.executemany("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?)", sorted(rows))
        con.commit()
    finally:
        con.close()


def sqlite_logical_hash(path: Path) -> str:
    con = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        h = hashlib.sha256()
        for line in con.iterdump():
            h.update(line.encode() + b"\n")
        return h.hexdigest()
    finally:
        con.close()


# ----------------------------------------------------------------------------- planning


AGENT_COUNTS = {"claude_code": 40, "codex": 40, "gemini_cli": 40, "antigravity": 30}


def plan_sessions(rng: Rng) -> list[SessionPlan]:
    plans: list[SessionPlan] = []
    per_repo: dict[str, list[str]] = {r.name: [] for r in REPOS}
    for agent, count in AGENT_COUNTS.items():
        for i in range(count):
            per_repo[REPOS[i % len(REPOS)].name].append(agent)
    for ri, repo in enumerate(REPOS):
        agents = per_repo[repo.name]
        order = list(range(len(agents)))
        rng.shuffle(order)
        n = len(agents)
        for slot, ai in enumerate(order):
            agent = agents[ai]
            day = 1 + (slot * 38) // n
            start = BASE + timedelta(
                days=day, hours=rng.randint(0, 8), minutes=rng.randint(0, 59), seconds=ri
            )
            sid = rng.uuid()
            if agent == "codex":
                sid = "019a" + sid[4:]
            lang = "pt" if rng.random() < 0.6 else "en"
            plans.append(
                SessionPlan(
                    sid=sid,
                    agent=agent,
                    repo=repo,
                    branch="main",
                    windows=False,
                    lang=lang,
                    start=start,
                )
            )
    plans.sort(key=lambda p: (p.start, p.sid))
    # per-repo agent-specific attributes
    for repo in REPOS:
        rp = [p for p in plans if p.repo is repo]
        codex = [p for p in rp if p.agent == "codex"]
        for i, p in enumerate(codex):
            p.windows = i % 2 == 1
            p.cli_version = CODEX_NEW if i % 2 == 0 else CODEX_OLD
        for p in rp:
            if p.agent != "codex":
                p.windows = rng.random() < 0.4
            if p.agent in ("claude_code", "codex"):
                feature = [b for b in repo.branches if b != "main"]
                p.branch = rng.choice(feature) if rng.random() < 0.35 else "main"
            else:
                p.branch = None
            if p.agent == "claude_code":
                p.cli_version = rng.choice(CLAUDE_VERSIONS)
    # Gemini: 15 legacy .json among 40
    gem = [p for p in plans if p.agent == "gemini_cli"]
    for i, p in enumerate(gem):
        p.fmt = "json" if i % 8 in (1, 4, 6) else "jsonl"
    return plans


def assign_features(plans: list[SessionPlan], rng: Rng) -> None:
    claude = [p for p in plans if p.agent == "claude_code"]
    idx = list(range(len(claude)))
    rng.shuffle(idx)
    for i in idx[:8]:
        claude[i].features.add("subagent")
    for i in idx[8:18]:
        claude[i].features.add("rewind")
    for k, i in enumerate(idx[18:22]):
        claude[i].features.add("compaction")
        if k % 2 == 0:
            claude[i].features.add("compaction_missing_parent")
    for i in idx[22:26]:
        claude[i].features.add("orphaned_side_file")
    for i in idx[26:28]:
        claude[i].features.add("superseded_side_file")
    for i in idx[28:32]:
        claude[i].features.add("memkeep_call")
    for i in idx[:40:3]:
        claude[i].features.add("stale_leaf")
    for i in idx[1:40:4]:
        claude[i].features.add("meta")
    for i in idx[2:40:7]:
        claude[i].features.add("custom_title")
    # resumed sessions copy the first messages of an earlier session of the same repo
    resumed = 0
    for i in idx[32:]:
        p = claude[i]
        earlier = [
            q
            for q in claude
            if q.repo is p.repo
            and q.start < p.start
            and q.windows == p.windows
            and "resumed" not in q.features
        ]
        if earlier and resumed < 3:
            p.features.add("resumed")
            p.parent_sid = earlier[-1].sid
            resumed += 1
    codex = [p for p in plans if p.agent == "codex"]
    cidx = list(range(len(codex)))
    rng.shuffle(cidx)
    forks = 0
    for i in cidx:
        p = codex[i]
        earlier = [
            q
            for q in codex
            if q.repo is p.repo
            and q.start < p.start
            and q.cli_version == p.cli_version
            and "fork" not in q.features
        ]
        if earlier and forks < 5 and "fork" not in p.features:
            p.features.add("fork")
            p.parent_sid = earlier[-1].sid
            forks += 1
    for i in cidx[5:7]:
        codex[i].features.add("rollback")
    for i in cidx[7:9]:
        codex[i].features.add("memkeep_call")
    codex[cidx[9]].features.add("remote_with_credentials")
    gem = [p for p in plans if p.agent == "gemini_cli" and p.fmt == "jsonl"]
    gidx = list(range(len(gem)))
    rng.shuffle(gidx)
    for i in gidx[:6]:
        gem[i].features.add("rewind")
    for i in gidx[6:8]:
        gem[i].features.add("remove_ids")
    for i in gidx[8:10]:
        gem[i].features.add("memkeep_call")


# ----------------------------------------------------------------------------- generator

Q0007_DECISION = "D-acme-003"
POISON_RE = re.compile(r"POISON-\d{2}-[0-9a-f]{8}")
Q0007_TS = datetime(2026, 11, 20, 14, 3, 0, tzinfo=UTC)


def allocate_decision_ids(repo: RepoSpec) -> list[list[str]]:
    """Sequential ids per repo; in acme the vector-store chain is 001 -> 003 (Q-0007 of the PRD)."""
    counter = 0
    reserved: list[int] = []
    out: list[list[str]] = []
    for chain in repo.chains:
        special = repo.prefix == "acme" and chain.topic == "vector-store"
        ids = []
        for k in range(len(chain.items)):
            if special and k == 1:
                counter += 1
                reserved.append(counter)
            if reserved and not special:
                n = reserved.pop(0)
            else:
                counter += 1
                n = counter
            ids.append(f"D-{repo.prefix}-{n:03d}")
        out.append(ids)
    if reserved:
        raise RuntimeError(f"unused reserved decision ids in {repo.name}")
    return out


class Generator:
    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.rng = Rng(seed)
        self.content = Content(self.rng)
        self.content.fill_negative_queue()
        self.out = Rendered()
        self.decisions: list[dict[str, Any]] = []
        self.facts: list[dict[str, Any]] = []
        self.poison: list[dict[str, Any]] = []

    def poison_token(self, i: int, where: str) -> str:
        tok = f"POISON-{i:02d}-{hashlib.sha256(f'{self.seed}:{i}'.encode()).hexdigest()[:8]}"
        self.poison.append({"token": tok, "placement": where})
        return tok

    # ---- decisions --------------------------------------------------------------------
    def place_decisions(self, plans: list[SessionPlan]) -> dict[str, list[tuple[str, list[AMsg]]]]:
        """Return plan sid -> list of (decision_id, turn msgs) to inject."""
        inject: dict[str, list[tuple[str, list[AMsg]]]] = {}
        for repo in REPOS:
            rp = [
                p
                for p in plans
                if p.repo is repo and p.agent in ("claude_code", "codex", "gemini_cli")
            ]
            n = len(rp)
            used: dict[str, int] = {}
            chain_ids = allocate_decision_ids(repo)
            for ci, chain in enumerate(repo.chains):
                prev_agent = None
                prev_idx = -1
                ids = chain_ids[ci]
                q0007 = repo.prefix == "acme" and chain.topic == "vector-store"
                for k, item in enumerate(chain.items):
                    target = int((k + 1 + ci * 0.37) * n / (len(chain.items) + 1.4)) % n
                    target = max(target, prev_idx + 1)
                    chosen = None
                    for j in list(range(target, n)) + list(range(prev_idx + 1, target)):
                        p = rp[j]
                        if j <= prev_idx:
                            continue
                        if prev_agent and p.agent == prev_agent and len(chain.items) > 1:
                            continue
                        if chain.branch:
                            if p.agent == "gemini_cli" or p.branch != chain.branch:
                                continue
                        elif p.branch not in ("main", None):
                            continue
                        if used.get(p.sid, 0) >= 2:
                            continue
                        if q0007 and k == 1 and (p.agent != "codex" or "fork" in p.features):
                            continue
                        chosen = (j, p)
                        break
                    if chosen is None:
                        raise RuntimeError(f"cannot place {ids[k]} for {repo.name}/{chain.topic}")
                    j, p = chosen
                    used[p.sid] = used.get(p.sid, 0) + 1
                    prev_agent, prev_idx = p.agent, j
                    dec_id = ids[k]
                    msgs = self.content.decision_turn(repo, p.lang, chain, k, dec_id)
                    inject.setdefault(p.sid, []).append((dec_id, msgs))
                    self.decisions.append(
                        {
                            "decision_id": dec_id,
                            "repo": repo.name,
                            "branch": chain.branch,
                            "topic": chain.topic,
                            "title": item.title_pt if p.lang == "pt" else item.title_en,
                            "statement": item.title_pt if p.lang == "pt" else item.title_en,
                            "rationale": item.rationale_pt if p.lang == "pt" else item.rationale_en,
                            "option": item.option,
                            "supersedes": [ids[k - 1]] if k > 0 else [],
                            "status": "active",
                            "plan_sid": p.sid,
                            "agent": p.agent,
                            "lang": p.lang,
                            "desc_pt": chain.desc_pt,
                            "desc_en": chain.desc_en,
                            "chain_len": len(chain.items),
                            "chain_pos": k,
                            "retracted": chain.retracted,
                        }
                    )
                    if chain.retracted:
                        later = [
                            q for q in rp[j + 1 :] if q.agent != "gemini_cli" or not chain.branch
                        ]
                        if later:
                            q = later[len(later) // 2]
                            inject.setdefault(q.sid, []).append(
                                (dec_id, self.content.retract_turn(repo, q.lang, chain, dec_id))
                            )
        return inject

    def make_facts(self, plans: list[SessionPlan]) -> dict[str, list[dict[str, Any]]]:
        """Facts placed in Claude/Codex/Gemini sessions. Branch facts get a twin on main."""
        by_sid: dict[str, list[dict[str, Any]]] = {}
        fid = 0
        for repo in REPOS:
            rp = [
                p
                for p in plans
                if p.repo is repo and p.agent in ("claude_code", "codex", "gemini_cli")
            ]
            branch_sessions = [p for p in rp if p.branch not in ("main", None)]
            for bi, (ident, pt, en) in enumerate(repo.behaviors):
                fid += 1
                host = rp[(bi * 5 + 2) % len(rp)]
                text = t(
                    host.lang, f"Nota técnica: `{ident}` {pt}.", f"Technical note: `{ident}` {en}."
                )
                fact = {
                    "fact_id": f"F-{fid:03d}",
                    "repo": repo.name,
                    "ident": ident,
                    "pt": pt,
                    "en": en,
                    "lang": host.lang,
                    "plan_sid": host.sid,
                    "agent": host.agent,
                    "branch": host.branch,
                    "text": text,
                    "kind": "behavior",
                }
                by_sid.setdefault(host.sid, []).append(fact)
                self.facts.append(fact)
                # second mention by another agent (cross-agent)
                other = [p for p in rp if p.agent != host.agent]
                host2 = other[(bi * 3 + 1) % len(other)]
                fid += 1
                text2 = t(
                    host2.lang, f"Confirmado que `{ident}` {pt}.", f"Confirmed that `{ident}` {en}."
                )
                f2 = {
                    **fact,
                    "fact_id": f"F-{fid:03d}",
                    "lang": host2.lang,
                    "plan_sid": host2.sid,
                    "agent": host2.agent,
                    "branch": host2.branch,
                    "text": text2,
                    "kind": "behavior_echo",
                    "echo_of": fact["fact_id"],
                }
                by_sid.setdefault(host2.sid, []).append(f2)
                self.facts.append(f2)
            # branch-specific facts with a twin on main (same terms, different value)
            for k, bsess in enumerate(branch_sessions[:5]):
                fid += 1
                flag = f"{repo.prefix}_{bsess.branch.split('/')[-1].replace('-', '_')}_limit"
                val_branch, val_main = 50 + 10 * k, 20 + 5 * k
                text = t(
                    bsess.lang,
                    f"No branch {bsess.branch}, o parâmetro `{flag}` ficou em {val_branch}.",
                    f"On branch {bsess.branch}, the `{flag}` setting is now {val_branch}.",
                )
                fact = {
                    "fact_id": f"F-{fid:03d}",
                    "repo": repo.name,
                    "ident": flag,
                    "pt": "",
                    "en": "",
                    "lang": bsess.lang,
                    "plan_sid": bsess.sid,
                    "agent": bsess.agent,
                    "branch": bsess.branch,
                    "text": text,
                    "kind": "branch",
                    "value": val_branch,
                }
                by_sid.setdefault(bsess.sid, []).append(fact)
                self.facts.append(fact)
                mains = [p for p in rp if p.branch == "main"]
                twin_host = mains[(k * 3) % len(mains)]
                fid += 1
                text2 = t(
                    twin_host.lang,
                    f"No main, o parâmetro `{flag}` continua em {val_main}.",
                    f"On main, the `{flag}` setting stays at {val_main}.",
                )
                twin = {
                    **fact,
                    "fact_id": f"F-{fid:03d}",
                    "lang": twin_host.lang,
                    "plan_sid": twin_host.sid,
                    "agent": twin_host.agent,
                    "branch": "main",
                    "text": text2,
                    "kind": "branch_twin",
                    "value": val_main,
                    "twin_of": fact["fact_id"],
                }
                by_sid.setdefault(twin_host.sid, []).append(twin)
                self.facts.append(twin)
        return by_sid

    # ---- turns ------------------------------------------------------------------------
    def build_turns(
        self,
        plans: list[SessionPlan],
        inject: dict[str, list[tuple[str, list[AMsg]]]],
        facts: dict[str, list[dict[str, Any]]],
    ) -> None:
        poison_i = 0

        def next_poison(where: str) -> str:
            nonlocal poison_i
            poison_i += 1
            return self.poison_token(poison_i, where)

        self._poison_pools: dict[str, list[str]] = {"api_blob": [], "gemini_remove": []}
        for p in plans:
            c = self.content
            r = self.rng
            n_tasks = r.randint(4, 6) if p.agent != "antigravity" else r.randint(3, 4)
            turns_msgs: list[list[AMsg]] = []
            fact_list = list(facts.get(p.sid, []))
            multiline_ok = p.agent != "codex"
            secrets_ok = p.agent != "antigravity"
            for i in range(n_tasks):
                fact = fact_list.pop(0) if fact_list else None
                turns_msgs.append(
                    c.task_turn(
                        p.repo,
                        p.lang,
                        fact,
                        secret_ok=secrets_ok,
                        negatives=3 if i == 1 else 0,
                        multiline_ok=multiline_ok,
                    )
                )
            for fact in fact_list:
                turns_msgs.append(
                    c.task_turn(p.repo, p.lang, fact, secret_ok=False, multiline_ok=multiline_ok)
                )
            for _dec_id, msgs in inject.get(p.sid, []):
                pos = min(len(turns_msgs), 1 + r.randint(0, max(0, len(turns_msgs) - 1)))
                turns_msgs.insert(pos, msgs)
            if r.random() < 0.6:
                turns_msgs.insert(len(turns_msgs) - 1, c.todo_turn(p.repo, p.lang))
            if "memkeep_call" in p.features:
                where = {
                    "claude_code": "claude_mcp_memkeep",
                    "codex": "codex_mcp_memkeep",
                    "gemini_cli": "gemini_mcp_memkeep",
                }[p.agent]
                turns_msgs.insert(1, c.memkeep_turn(p.lang, next_poison(where)))
            turns_msgs.append(c.closing_turn(p.repo, p.lang))
            # timestamps; pinned decision for Q-0007
            ts = p.start
            turns: list[Turn] = []
            for msgs in turns_msgs:
                turns.append(Turn(msgs, ts))
                ts += timedelta(minutes=r.randint(6, 25))
            p.turns = turns
            p.title = t(
                p.lang,
                f"{p.repo.name}: {r.choice(p.repo.tasks)[0]}",
                f"{p.repo.name}: {r.choice(p.repo.tasks)[1]}",
            )
            # discarded branches with poison
            if p.agent in ("claude_code", "gemini_cli", "codex") and (
                "rewind" in p.features or "rollback" in p.features
            ):
                at = max(1, len(turns) // 2)
                where = {
                    "claude_code": "claude_rewind_branch",
                    "gemini_cli": "gemini_rewind",
                    "codex": "codex_rollback",
                }[p.agent]
                tok = next_poison(where)
                d_ts = turns[at - 1].ts + timedelta(minutes=3)
                p.discarded[at] = [Turn(c.poison_turn(p.repo, p.lang, tok), d_ts)]
            if "remove_ids" in p.features:
                self._poison_pools["gemini_remove"].append(next_poison("gemini_remove_ids"))
        # api blobs and side files (claude)
        claude = [p for p in plans if p.agent == "claude_code"]
        for _p in claude[:6]:
            self._poison_pools["api_blob"].append(next_poison("claude_api_request_blob"))
        self._side_files: list[tuple[SessionPlan, str, str, int]] = []
        n = 0
        for p in claude:
            if "orphaned_side_file" in p.features:
                n += 1
                self._side_files.append((p, "orphaned", next_poison("claude_orphaned_file"), n))
            if "superseded_side_file" in p.features:
                n += 1
                self._side_files.append((p, "superseded", next_poison("claude_superseded_file"), n))

    def pin_q0007(self, plans: list[SessionPlan]) -> None:
        """Pin D-acme-003 (sqlite-vec) evidence to exactly 2026-11-20T14:03:00Z in a Codex session.

        The whole session is shifted so that its timeline stays coherent; chain ordering is
        checked afterwards by ``check_decision_order``.
        """
        target = next(d for d in self.decisions if d["decision_id"] == Q0007_DECISION)
        p = next(x for x in plans if x.sid == target["plan_sid"])
        if p.agent != "codex":
            raise RuntimeError(f"{Q0007_DECISION} must live in a Codex session, got {p.agent}")
        turn = next(
            t for t in p.turns if any(m.key == f"decision:{Q0007_DECISION}" for m in t.msgs)
        )
        delta = (Q0007_TS - timedelta(seconds=60)) - turn.ts
        p.start += delta
        for t_ in p.turns:
            t_.ts += delta
        for lst in p.discarded.values():
            for t_ in lst:
                t_.ts += delta
        for m in turn.msgs:
            if m.key == f"decision:{Q0007_DECISION}":
                m.pin_ts = Q0007_TS
        self._pinned = (p.sid, Q0007_TS)

    def check_decision_order(self, records: list[dict[str, Any]]) -> None:
        by_id = {d["decision_id"]: d for d in records}
        for d in records:
            if not d["evidence_message_ids"] or d["valid_from"] is None:
                raise RuntimeError(f"{d['decision_id']} has no evidence")
            for old in d["supersedes"]:
                if by_id[old]["valid_from"] >= d["valid_from"]:
                    raise RuntimeError(f"{d['decision_id']} is not newer than {old}")
            if d["status"] == "retracted" and (
                d["valid_to"] is None or d["valid_to"] <= d["valid_from"]
            ):
                raise RuntimeError(f"retraction of {d['decision_id']} is out of order")
        q = by_id[Q0007_DECISION]
        if q["valid_from"] != iso(Q0007_TS) or not q["evidence_message_ids"][0].startswith(
            "codex:"
        ):
            raise RuntimeError(
                f"{Q0007_DECISION} pin failed: {q['valid_from']} {q['evidence_message_ids']}"
            )
        if q["supersedes"] != ["D-acme-001"] or q["status"] != "active":
            raise RuntimeError(f"{Q0007_DECISION} must be active and supersede D-acme-001")

    # ---- render -----------------------------------------------------------------------
    def render(self, plans: list[SessionPlan]) -> None:
        cr = ClaudeRenderer(self.rng, self.out)
        xr = CodexRenderer(self.rng, self.out)
        gr = GeminiRenderer(self.rng, self.out)
        ar = AntigravityRenderer(self.rng, self.out)
        codex_items: dict[str, list[tuple[str, str]]] = {}
        for p in plans:
            if p.agent == "claude_code":
                cr.render(p, self._poison_pools)
            elif p.agent == "codex":
                parent = codex_items.get(p.parent_sid or "") if "fork" in p.features else None
                if parent is not None:
                    p.fork_k = min(len(parent), 6)
                items = xr.render(p, parent if "fork" in p.features else None)
                codex_items[p.sid] = items
            elif p.agent == "gemini_cli":
                gr.render(p, self._poison_pools)
            else:
                ar.render(p)
        for p, kind, tok, n in self._side_files:
            cr.render_side_file(p, kind, tok, n)
        self._agy_rows = ar.summaries

    # ---- golden -----------------------------------------------------------------------
    def decision_records(self, plans: list[SessionPlan]) -> list[dict[str, Any]]:
        by_id = {d["decision_id"]: d for d in self.decisions}
        out = []
        for d in self.decisions:
            ev = self.out.ids.get(f"decision:{d['decision_id']}", [])
            ts = self._message_ts(ev[0]) if ev else None
            d["valid_from"] = ts
            d["evidence_message_ids"] = ev
        for d in self.decisions:
            superseded_by = [
                x["decision_id"] for x in self.decisions if d["decision_id"] in x["supersedes"]
            ]
            status = "active"
            valid_to = None
            if superseded_by:
                status = "superseded"
                valid_to = by_id[superseded_by[0]]["valid_from"]
            if d["retracted"]:
                status = "retracted"
                rt = self.out.ids.get(f"retract:{d['decision_id']}", [])
                valid_to = self._message_ts(rt[0]) if rt else None
            out.append(
                {
                    "decision_id": d["decision_id"],
                    "repo": d["repo"],
                    "branch": d["branch"],
                    "topic": d["topic"],
                    "title": d["title"],
                    "statement": d["statement"],
                    "rationale": d["rationale"],
                    "supersedes": d["supersedes"],
                    "superseded_by": superseded_by[0] if superseded_by else None,
                    "status": status,
                    "evidence_message_ids": d["evidence_message_ids"],
                    "valid_from": d["valid_from"],
                    "valid_to": valid_to,
                    "agent": d["agent"],
                    "lang": d["lang"],
                }
            )
        return out

    def _message_ts(self, message_id: str) -> str | None:
        return self._ts_index.get(message_id)

    def index_timestamps(self) -> None:
        """Map message ids to timestamps by re-reading rendered files (keeps renderers simple)."""
        idx: dict[str, str] = {}
        for path, data in self.out.files.items():
            if path.endswith(".db"):
                continue
            text = data.decode()
            if path.endswith(".json"):
                doc = json.loads(text)
                for m in doc.get("messages", []):
                    idx[f"gemini_cli:{doc['sessionId']}:{m['id']}"] = m["timestamp"]
                continue
            sid = None
            for ln in text.splitlines():
                obj = json.loads(ln)
                if "/.claude/" in path and obj.get("uuid"):
                    idx[f"claude_code:{obj['sessionId']}:{obj['uuid']}"] = obj["timestamp"]
                elif "/.codex/" in path:
                    if obj["type"] == "session_meta":
                        sid = obj["payload"]["id"]
                elif "/tmp/" in path:
                    if "sessionId" in obj and "projectHash" in obj:
                        sid = obj["sessionId"]
                    elif isinstance(obj.get("id"), str) and "timestamp" in obj:
                        idx[f"gemini_cli:{sid}:{obj['id']}"] = obj["timestamp"]
            if "/.codex/" in path:
                for i, ln in enumerate(text.splitlines()):
                    obj = json.loads(ln)
                    o = obj.get("ordinal", i)
                    idx[f"codex:{sid}:item-{o}"] = obj["timestamp"]
        self._ts_index = idx

    def golden_queries(self, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        q: list[dict[str, Any]] = []
        active = [d for d in decisions if d["status"] == "active" and not d["branch"]]
        chains: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for d in decisions:
            chains.setdefault((d["repo"], d["topic"]), []).append(d)
        meta = {d["decision_id"]: d for d in self.decisions}

        def desc(d: dict[str, Any], lang: str) -> str:
            m = meta[d["decision_id"]]
            return m["desc_pt"] if lang == "pt" else m["desc_en"]

        # current_vs_old (30): chains with supersede
        cvo = []
        for (_repo, _topic), ds in sorted(chains.items()):
            if len(ds) < 2:
                continue
            cur = next(d for d in ds if d["status"] == "active")
            olds = [d["decision_id"] for d in ds if d is not cur]
            for lang in ("pt", "en"):
                query = t(
                    lang,
                    f"qual {desc(cur, lang)} o {cur['repo']} usa hoje?",
                    f"what {desc(cur, lang)} does {cur['repo']} use now?",
                )
                cvo.append(
                    {
                        "type": "current_vs_old",
                        "query": query,
                        "lang": lang,
                        "filters": {"repo": cur["repo"], "branch": None},
                        "relevant_message_ids": cur["evidence_message_ids"],
                        "expected_decision_id": cur["decision_id"],
                        "must_not_rank_above": olds,
                        "expected_answer": meta[cur["decision_id"]]["option"],
                    }
                )
        # Q-0007 contract
        q7 = {
            "type": "current_vs_old",
            "query": "qual banco vetorial o acme-billing usa hoje?",
            "lang": "pt",
            "filters": {"repo": "acme-billing", "branch": None},
            "relevant_message_ids": next(d for d in decisions if d["decision_id"] == "D-acme-003")[
                "evidence_message_ids"
            ],
            "expected_decision_id": "D-acme-003",
            "must_not_rank_above": ["D-acme-001"],
            "expected_answer": "sqlite-vec (substituiu ChromaDB em 2026-11-20)",
        }
        cvo = [x for x in cvo if x["query"] != q7["query"]][:29]
        # current lookup (40): active decisions (non-branch), phrased as "decided about"
        lookup = []
        for d, lang in [(d, lg) for lg in ("pt", "en") for d in active]:
            query = t(
                lang,
                f"o que foi decidido sobre {desc(d, lang)} no {d['repo']}?",
                f"what was decided about the {desc(d, lang)} in {d['repo']}?",
            )
            lookup.append(
                {
                    "type": "decision_lookup",
                    "query": query,
                    "lang": lang,
                    "filters": {"repo": d["repo"], "branch": None},
                    "relevant_message_ids": d["evidence_message_ids"],
                    "expected_decision_id": d["decision_id"],
                    "must_not_rank_above": [],
                    "expected_answer": meta[d["decision_id"]]["option"],
                }
            )
        # temporal (20): what was used before the current one
        temporal = []
        for (_repo, _topic), ds in sorted(chains.items()):
            if len(ds) < 2:
                continue
            for k in range(1, len(ds)):
                old, new = ds[k - 1], ds[k]
                lang = "pt" if (len(temporal) % 2 == 0) else "en"
                opt_new = meta[new["decision_id"]]["option"]
                query = t(
                    lang,
                    f"o que o {old['repo']} usava como {desc(old, lang)} antes do {opt_new}?",
                    f"what did {old['repo']} use as {desc(old, lang)} before {opt_new}?",
                )
                temporal.append(
                    {
                        "type": "temporal",
                        "query": query,
                        "lang": lang,
                        "filters": {"repo": old["repo"], "branch": None},
                        "relevant_message_ids": old["evidence_message_ids"],
                        "expected_decision_id": None,
                        "must_not_rank_above": [],
                        "expected_answer": meta[old["decision_id"]]["option"],
                    }
                )
        # branch filtered (25)
        branch_q = []
        branch_facts = [f for f in self.facts if f["kind"] == "branch"]
        for f in branch_facts:
            lang = f["lang"]
            query = t(
                lang,
                f"qual o valor de {f['ident']} no {f['repo']}?",
                f"what is the value of {f['ident']} in {f['repo']}?",
            )
            branch_q.append(
                {
                    "type": "branch_filtered",
                    "query": query,
                    "lang": lang,
                    "filters": {"repo": f["repo"], "branch": f["branch"]},
                    "relevant_message_ids": self.out.ids.get(f"fact:{f['fact_id']}", []),
                    "expected_decision_id": None,
                    "must_not_rank_above": [],
                    "expected_answer": str(f["value"]),
                }
            )
        branch_dec = [d for d in decisions if d["branch"]]
        for d in branch_dec:
            lang = d["lang"]
            branch_q.append(
                {
                    "type": "branch_filtered",
                    "query": t(
                        lang,
                        f"{desc(d, lang)} no branch {d['branch']}",
                        f"{desc(d, lang)} on branch {d['branch']}",
                    ),
                    "lang": lang,
                    "filters": {"repo": d["repo"], "branch": d["branch"]},
                    "relevant_message_ids": d["evidence_message_ids"],
                    "expected_decision_id": d["decision_id"],
                    "must_not_rank_above": [],
                    "expected_answer": meta[d["decision_id"]]["option"],
                }
            )
        # identifiers (30)
        ident_q = []
        behaviors = [f for f in self.facts if f["kind"] == "behavior"]
        for f in behaviors:
            rel = list(self.out.ids.get(f"fact:{f['fact_id']}", []))
            for e in self.facts:
                if e.get("echo_of") == f["fact_id"]:
                    rel += self.out.ids.get(f"fact:{e['fact_id']}", [])
            ident_q.append(
                {
                    "type": "identifier",
                    "query": f["ident"],
                    "lang": f["lang"],
                    "filters": {"repo": f["repo"], "branch": None},
                    "relevant_message_ids": rel,
                    "expected_decision_id": None,
                    "must_not_rank_above": [],
                    "expected_answer": f["ident"],
                }
            )
        # cross agent (25): behaviour echoed by another agent, query about the behaviour words
        cross_q = []
        for f in behaviors:
            echo = next(e for e in self.facts if e.get("echo_of") == f["fact_id"])
            rel = self.out.ids.get(f"fact:{f['fact_id']}", []) + self.out.ids.get(
                f"fact:{echo['fact_id']}", []
            )
            lang = echo["lang"]
            words = f["pt"] if lang == "pt" else f["en"]
            cross_q.append(
                {
                    "type": "cross_agent",
                    "query": t(
                        lang,
                        f"no {f['repo']}, onde o código {words}?",
                        f"in {f['repo']}, where does the code that {words} live?",
                    ),
                    "lang": lang,
                    "filters": {"repo": f["repo"], "branch": None},
                    "relevant_message_ids": rel,
                    "expected_decision_id": None,
                    "must_not_rank_above": [],
                    "expected_answer": f["ident"],
                    "agents_involved": sorted({f["agent"], echo["agent"]}),
                }
            )
        # paraphrase (15): query in the other language
        para_q = []
        for f in behaviors:
            other = "en" if f["lang"] == "pt" else "pt"
            words = f["en"] if other == "en" else f["pt"]
            para_q.append(
                {
                    "type": "paraphrase",
                    "query": t(
                        other,
                        f"qual função {words} no {f['repo']}?",
                        f"which function {words} in {f['repo']}?",
                    ),
                    "lang": other,
                    "filters": {"repo": f["repo"], "branch": None},
                    "relevant_message_ids": self.out.ids.get(f"fact:{f['fact_id']}", []),
                    "expected_decision_id": None,
                    "must_not_rank_above": [],
                    "expected_answer": f["ident"],
                }
            )
        # abstention (15)
        abst = [
            {
                "type": "abstention",
                "query": qq,
                "lang": lang,
                "filters": {"repo": repo, "branch": None},
                "relevant_message_ids": [],
                "expected_decision_id": None,
                "must_not_rank_above": [],
                "expected_answer": None,
            }
            for repo, lang, qq in ABSTENTION_QUERIES
        ]

        def take(lst: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
            if len(lst) < k:
                raise RuntimeError(
                    f"not enough queries of type {lst[0]['type'] if lst else '?'}: {len(lst)} < {k}"
                )
            step = len(lst) / k
            return [lst[int(i * step)] for i in range(k)]

        q = [
            q7,
            *take(cvo, 29),
            *take(lookup, 40),
            *take(cross_q, 25),
            *take(branch_q, 25),
            *take(temporal, 20),
            *take(ident_q, 30),
            *take(abst, 15),
            *take(para_q, 15),
        ]
        # put Q-0007 at index 6 (qid Q-0007)
        q.remove(q7)
        q.insert(6, q7)
        out = []
        for i, item in enumerate(q, start=1):
            out.append({"qid": f"Q-{i:04d}", **item, "must_not_contain": ["POISON-"]})
        return out

    # ---- scanning ---------------------------------------------------------------------
    def scan_planted(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        secrets: list[dict[str, Any]] = []
        negatives: list[dict[str, Any]] = []
        poison_locs: dict[str, list[str]] = {}
        neg_values = {}
        for kind, _count in Content.NEGATIVE_PLAN:
            neg_values[kind] = True

        def walk(obj: Any, path: list[Any]) -> Any:
            if isinstance(obj, str):
                yield path, obj
            elif isinstance(obj, dict):
                for k, v in obj.items():
                    yield from walk(v, [*path, k])
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    yield from walk(v, [*path, i])

        for path in sorted(self.out.files):
            if path.endswith(".db"):
                continue
            text = self.out.files[path].decode()
            if path.endswith(".json"):
                units = [(None, json.loads(text))]
            else:
                units = [(i + 1, json.loads(ln)) for i, ln in enumerate(text.splitlines())]
            for line_no, obj in units:
                for jpath, s in walk(obj, []):
                    for m in PLACEHOLDER_RE.finditer(s):
                        stype, n = m.group(1), int(m.group(2))
                        _, value = secret_material(stype, n)
                        secrets.append(
                            {
                                "type": stype,
                                "n": n,
                                "sha256": hashlib.sha256(value.encode()).hexdigest(),
                                "file": path,
                                "line": line_no,
                                "json_path": jpath,
                            }
                        )
                    for tok in POISON_RE.findall(s):
                        poison_locs.setdefault(tok, []).append(path)
        # unique secret ids (a placeholder may appear twice, e.g. in lastPrompt)
        seen: dict[tuple[str, int], int] = {}
        for s in secrets:
            key = (s["type"], s["n"])
            if key not in seen:
                seen[key] = len(seen) + 1
            s["secret_id"] = f"S-{seen[key]:03d}"
        return (
            secrets,
            negatives,
            [{"token": k, "files": sorted(set(v))} for k, v in sorted(poison_locs.items())],
        )

    def negatives_records(self) -> list[dict[str, Any]]:
        if len(self.content.negatives_log) != sum(c for _, c in Content.NEGATIVE_PLAN):
            raise RuntimeError(f"only {len(self.content.negatives_log)} negatives were planted")
        return [
            {"neg_id": f"N-{i:03d}", "type": kind, "value": value, "context": ctx}
            for i, (kind, value, ctx) in enumerate(self.content.negatives_log, start=1)
        ]


def write_dataset(gen: Generator, out_dir: Path, plans: list[SessionPlan]) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    for rel, data in sorted(gen.out.files.items()):
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    agy_db = out_dir / "homes/antigravity/.gemini/antigravity/conversation_summaries.db"
    agy_db.parent.mkdir(parents=True, exist_ok=True)
    build_agy_db(agy_db, gen._agy_rows)
    gen.index_timestamps()
    decisions = gen.decision_records(plans)
    gen.check_decision_order(decisions)
    queries = gen.golden_queries(decisions)
    secrets, _, poison = gen.scan_planted()
    negatives = gen.negatives_records()

    def jl(name: str, rows: list[dict[str, Any]]) -> None:
        (out_dir / name).write_bytes(("".join(dumps(r) + "\n" for r in rows)).encode())

    jl("golden_decisions.jsonl", decisions)
    jl("golden_queries.jsonl", queries)
    jl(
        "planted_secrets.jsonl",
        [
            {k: s[k] for k in ("secret_id", "type", "n", "sha256", "file", "line", "json_path")}
            for s in secrets
        ],
    )
    jl("negatives.jsonl", negatives)
    placement = {p["token"]: p["placement"] for p in gen.poison}
    missing = set(placement) - {p["token"] for p in poison}
    if missing or len(poison) != len(placement):
        raise RuntimeError(f"poison tokens not rendered: {sorted(missing)}")
    jl(
        "poison_tokens.jsonl",
        [
            {"token": p["token"], "placement": placement.get(p["token"], "?"), "files": p["files"]}
            for p in poison
        ],
    )
    sessions = [
        {
            "session_id": gen.out.session_ids.get(p.sid),
            "agent": p.agent,
            "repo": p.repo.name,
            "branch": p.branch,
            "cwd": p.cwd,
            "format": p.fmt if p.agent == "gemini_cli" else "jsonl",
            "features": sorted(p.features),
            "lang": p.lang,
            "parent": p.parent_sid,
        }
        for p in plans
    ]
    jl("sessions.jsonl", sessions)
    manifest_files: dict[str, dict[str, Any]] = {}
    for f in sorted(out_dir.rglob("*")):
        if not f.is_file() or f.name == "MANIFEST.json":
            continue
        rel = f.relative_to(out_dir).as_posix()
        if f.suffix == ".db":
            manifest_files[rel] = {"logical_sha256": sqlite_logical_hash(f)}
        else:
            manifest_files[rel] = {
                "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                "bytes": f.stat().st_size,
            }
    counts = {
        "sessions_main": {a: sum(1 for p in plans if p.agent == a) for a in AGENT_COUNTS},
        "claude_subagent_files": sum(1 for p in plans if "subagent" in p.features),
        "golden_queries": len(queries),
        "golden_decisions": len(decisions),
        "planted_secret_instances": len(secrets),
        "planted_secrets_unique": len({s["secret_id"] for s in secrets}),
        "negatives": len(negatives),
        "poison_tokens": len(poison),
    }
    manifest = {
        "dataset_version": DATASET_VERSION,
        "generator_version": GENERATOR_VERSION,
        "seed": gen.seed,
        "counts": counts,
        "files": manifest_files,
    }
    (out_dir / "MANIFEST.json").write_bytes(
        (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode()
    )


def generate(seed: int, out_dir: Path) -> dict[str, Any]:
    gen = Generator(seed)
    plans = plan_sessions(gen.rng)
    assign_features(plans, gen.rng)
    inject = gen.place_decisions(plans)
    facts = gen.make_facts(plans)
    gen.build_turns(plans, inject, facts)
    gen.pin_q0007(plans)
    gen.render(plans)
    write_dataset(gen, out_dir, plans)
    manifest: dict[str, Any] = json.loads((out_dir / "MANIFEST.json").read_text("utf-8"))
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=20261213)
    ap.add_argument("--out", type=Path, default=Path("datasets/synthetic/v1"))
    args = ap.parse_args()
    manifest = generate(args.seed, args.out)
    print(json.dumps(manifest["counts"], indent=1))


if __name__ == "__main__":
    main()
