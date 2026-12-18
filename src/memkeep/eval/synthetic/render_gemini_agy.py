"""Gemini CLI and Antigravity renderers plus SQLite helper."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from memkeep.eval.synthetic.models import (
    ATool,
    Rng,
    SessionPlan,
    Turn,
    dumps,
    iso,
)
from memkeep.eval.synthetic.render_claude import Rendered

GEMINI_TOOL: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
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
    "agent": ("run_shell_command", lambda _a: {"command": "echo agent"}),
}

_PATCH_RESULTS_PROB = 0.4
_EPHEMERAL_PROB = 0.3


class GeminiRenderer:
    def __init__(self, rng: Rng, out: Rendered) -> None:
        self.rng = rng
        self.out = out

    def _build_tool_calls(
        self,
        sid: str,
        tools: list[ATool],
        ts_mid: tuple[Any, str],
        opts: tuple[bool, bool],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        ts, mid = ts_mid
        record, patch_results = opts
        calls: list[dict[str, Any]] = []
        patches: list[dict[str, Any]] = []
        for tool in tools:
            name, conv = GEMINI_TOOL[tool.kind]
            tcid = f"{name}-{self.rng.randint(10**12, 10**13)}"
            resp = {"output": tool.result}
            result = [{"functionResponse": {"id": tcid, "name": name, "response": resp}}]
            call: dict[str, Any] = {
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
                self.out.add_id(tool.result_key, f"gemini_cli:{sid}:{mid}#{tcid}")
        return calls, patches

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
                calls, call_patches = self._build_tool_calls(
                    p.sid, m.tools, (ts, mid), (record, patch_results)
                )
                rec["toolCalls"] = calls
                patches.extend(call_patches)
            recs.append(rec)
            if record:
                self.out.add_id(m.key, f"gemini_cli:{p.sid}:{mid}")
            pending_tools.extend(m.tools)
        return recs, patches

    def _render_jsonl_lines(
        self, p: SessionPlan, meta: dict[str, Any], poison: dict[str, list[str]]
    ) -> list[str]:
        lines = [dumps(meta)]
        for idx, turn in enumerate(p.turns):
            if idx in p.discarded:
                first_id = None
                for dturn in p.discarded[idx]:
                    recs, _ = self._records(p, dturn, False, False)
                    first_id = first_id or recs[0]["id"]
                    lines.extend(dumps(r) for r in recs)
                lines.append(dumps({"$rewindTo": first_id}))
            recs, patches = self._records(
                p, turn, True, patch_results=self.rng.random() < _PATCH_RESULTS_PROB
            )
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
        return lines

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
        lines = self._render_jsonl_lines(p, meta, poison)
        self.out.files[base + ".jsonl"] = ("\n".join(lines) + "\n").encode()


AGY_TOOL: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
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

    def _render_planner_step(
        self, p: SessionPlan, m: Any, ts: Any, step: int, lines: list[str]
    ) -> int:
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
                {"name": AGY_TOOL[x.kind][0], "args": AGY_TOOL[x.kind][1](x.args)} for x in m.tools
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
        return step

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
                else:
                    step = self._render_planner_step(p, m, ts, step, lines)
            if self.rng.random() < _EPHEMERAL_PROB:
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
