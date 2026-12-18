"""Synthetic session turn and secret content builders."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from memkeep.eval.datasets import MULTILINE_TYPES, SECRET_TYPES, placeholder
from memkeep.eval.synthetic.content import Chain, RepoSpec
from memkeep.eval.synthetic.models import REMOTE_SECRET, AMsg, ATool, Rng, dumps, t

_TEST_FAIL_PROB = 0.3
_SECRET_PROB = 0.55


@dataclass(frozen=True)
class TaskTurnOptions:
    secret_ok: bool = True
    negatives: int = 0
    multiline_ok: bool = True


_NEGATIVE_BUILDERS: dict[str, Callable[[Rng], tuple[str, str]]] = {
    "git_sha": lambda r: (
        v := r.hex(40),
        f"commit {v}\nAuthor: Dev <dev@example.invalid>\n\n    fix: rounding",
    ),
    "short_sha": lambda r: (v := r.hex(7), f"HEAD is now at {v} chore: bump deps"),
    "uuid": lambda r: (v := r.uuid(), f'{{"request_id": "{v}", "status": "ok"}}'),
    "lockfile_sha256": lambda r: (v := r.hex(64), f'"checksum": "sha256:{v}"'),
    "npm_integrity": lambda r: (
        v := "sha512-" + r.alnum(86) + "==",
        f'"integrity": "{v}"',
    ),
    "image_base64": lambda r: (
        v := "iVBORw0KGgoAAAANSUhEUgAAA" + r.alnum(60) + "AAAABJRU5ErkJggg==",
        f"data:image/png;base64,{v}",
    ),
    "session_id": lambda r: (v := "msg_01" + r.alnum(22), f"request {v} completed"),
    "url": lambda r: (
        v := f"https://docs.example.org/{r.alnum(8).lower()}/guide?page={r.randint(1, 9)}",
        f"ver {v}",
    ),
}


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
        name = ident.rsplit(".", maxsplit=1)[-1].rsplit("::", maxsplit=1)[-1]
        if repo.lang == "python":
            return (
                f"def {name}(ctx, payload):\n"
                "    result = ctx.engine.run(payload)\n"
                "    return result\n"
            )
        if repo.lang == "kotlin":
            return f"fun {name}(input: Input): Output {{\n    return engine.run(input)\n}}\n"
        if repo.lang == "rust":
            return f"pub fn {name}(input: &str) -> Result<Output> {{\n    engine::run(input)\n}}\n"
        if repo.lang == "typescript":
            return (
                f"export function {name}(input: Input): Output {{\n"
                "  return engine.run(input);\n"
                "}\n"
            )
        return f'resource "null_resource" "{name.replace(".", "_")}" {{\n  triggers = {{}}\n}}\n'

    def test_output(self, repo: RepoSpec, ok: bool, n: int) -> str:
        if repo.lang == "python":
            if ok:
                return f"{'.' * min(n, 40)}\n{n} passed in {n * 0.07:.2f}s"
            return (
                f"F{'.' * (n - 1)}\n"
                f"FAILED tests/test_core.py::test_case_{n} - AssertionError\n"
                f"1 failed, {n - 1} passed"
            )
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
            cmd_env = line.replace("Authorization: Bearer ", "API_BEARER=")
            return {"command": f"export {cmd_env} && ./scripts/smoke.sh"}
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
        builder = _NEGATIVE_BUILDERS.get(kind)
        if builder is None:
            raise ValueError(kind)
        return builder(self.rng)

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
    def _attach_secret(
        self,
        lang: str,
        multiline_ok: bool,
        msgs: list[AMsg],
        a1: AMsg,
        a2: AMsg,
    ) -> None:
        sec = self.next_secret(multiline_ok)
        if sec is None:
            return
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
                ATool("shell", {"command": "cat .env.local"}, carrier["result"], exit_code=0)
            )

    def task_turn(
        self,
        repo: RepoSpec,
        lang: str,
        fact: dict[str, Any] | None = None,
        opts: TaskTurnOptions | None = None,
    ) -> list[AMsg]:
        cfg = opts or TaskTurnOptions()
        r = self.rng
        task_pt, task_en = r.choice(repo.tasks)
        f = r.choice(repo.files)
        cmd = r.choice(repo.commands)
        ident = r.choice(repo.idents)
        user_text = t(
            lang, f"Preciso {task_pt}. Começa por `{f}`.", f"I need to {task_en}. Start with `{f}`."
        )
        ok = r.random() > _TEST_FAIL_PROB
        n_tests = r.randint(4, 30)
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
            tools=[ATool("read", {"path": f}, self.code_snippet(repo, ident))],
        )
        a2 = AMsg(
            "assistant",
            t(
                lang,
                "Aplicando a mudança e rodando os testes.",
                "Applying the change and running the tests.",
            ),
            tools=[
                ATool(
                    "edit",
                    {"path": f, "old": f"{ident}(ctx)", "new": f"{ident}(ctx, strict=True)"},
                    t(
                        lang,
                        f"Arquivo {f} atualizado.",
                        f"The file {f} has been updated successfully.",
                    ),
                ),
                ATool(
                    "shell",
                    {"command": cmd},
                    self.test_output(repo, ok, n_tests),
                    exit_code=0 if ok else 1,
                ),
            ],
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
        if cfg.secret_ok and r.random() < _SECRET_PROB:
            self._attach_secret(lang, cfg.multiline_ok, msgs, a1, a2)
        if cfg.negatives:
            ctxs = self.take_negatives(cfg.negatives)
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

    def retract_turn(self, lang: str, chain: Chain, dec_id: str) -> list[AMsg]:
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
                    f"Yes, retracted: we will not go ahead with '{title}'. "
                    "Things stay as they were.",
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
                    f"Resumo: alterações em `{f}` concluídas.\n"
                    f"Próximo passo: {tp}.\n"
                    f"Falta revisar os testes de `{f}`.",
                    f"Summary: changes in `{f}` are done.\n"
                    f"Next step: {te}.\n"
                    f"TODO: review the tests for `{f}`.",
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
