"""Codex native rollout renderer for synthetic sessions."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from memkeep.eval.datasets import placeholder
from memkeep.eval.synthetic.models import (
    CODEX_NEW,
    REMOTE,
    REMOTE_SECRET,
    Rng,
    SessionPlan,
    Turn,
    dumps,
    iso,
)
from memkeep.eval.synthetic.render_claude import Rendered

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

    def _build_meta(
        self, p: SessionPlan, parent_items: list[tuple[str, str]] | None
    ) -> dict[str, Any]:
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
        return meta

    def render(
        self, p: SessionPlan, parent_items: list[tuple[str, str]] | None = None
    ) -> list[tuple[str, str]]:
        new = p.cli_version == CODEX_NEW
        lines: list[str] = []
        ordinal = 0

        def emit(ts: datetime, typ: str, payload: dict[str, Any], key: str | None = None) -> None:
            nonlocal ordinal
            lines.append(self._line(ts, typ, payload, ordinal if new else None))
            if key:
                self.out.add_id(key, f"codex:{p.sid}:item-{ordinal}")
            ordinal += 1

        emit(p.start, "session_meta", self._build_meta(p, parent_items))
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
                last_dturn = p.discarded[idx][-1]
                emit(
                    last_dturn.ts + timedelta(minutes=2),
                    "event_msg",
                    {"type": "thread_rolled_back", "num_turns": len(p.discarded[idx])},
                )
            self._turn(p, turn, emit, new, record=True)
        path_day = p.start.strftime("%Y/%m/%d")
        stamp = p.start.strftime("%Y-%m-%dT%H-%M-%S")
        rollout = f"homes/codex/.codex/sessions/{path_day}/rollout-{stamp}-{p.sid}.jsonl"
        self.out.files[rollout] = ("\n".join(lines) + "\n").encode()
        self.out.session_ids[p.sid] = f"codex:{p.sid}"
        return [("item", item_line) for item_line in lines[1:]]

    def _emit_tool_call(
        self, p: SessionPlan, tool: Any, ts: datetime, emit: Any, record: bool
    ) -> None:
        call_id = "call_" + self.rng.alnum(24)
        name = CODEX_TOOL[tool.kind]
        if name == "apply_patch":
            patch = (
                f"*** Begin Patch\n*** Update File: {tool.args['path']}\n@@\n"
                f"-{tool.args.get('old', '')}\n"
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
                    "output": (f"Success. Updated the following files:\nM {tool.args['path']}"),
                },
                tool.result_key if record else None,
            )
            return
        if tool.kind == "read":
            args: dict[str, Any] = {
                "command": ["bash", "-lc", f"sed -n '1,80p' {tool.args['path']}"],
                "workdir": p.cwd,
            }
        elif tool.kind == "todo":
            plan_items: list[dict[str, Any]] = [
                {"step": x["content"], "status": x["status"]} for x in tool.args["todos"]
            ]
            args = {"explanation": "plan", "plan": plan_items}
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
            {"type": "function_call", "name": name, "arguments": dumps(args), "call_id": call_id},
        )
        output = (
            tool.result
            if tool.kind in ("todo", "memkeep")
            else dumps(
                {
                    "output": tool.result,
                    "metadata": {"exit_code": tool.exit_code or 0, "duration_seconds": 1.2},
                }
            )
        )
        emit(
            ts,
            "response_item",
            {"type": "function_call_output", "call_id": call_id, "output": output},
            tool.result_key if record else None,
        )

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
                self._emit_tool_call(p, tool, ts, emit, record)
