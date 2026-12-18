"""Claude Code native JSONL renderer for synthetic sessions."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from memkeep.eval.synthetic.corpus_content import Content
from memkeep.eval.synthetic.models import (
    AMsg,
    Rng,
    SessionPlan,
    Turn,
    dumps,
    iso,
    t,
)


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


CLAUDE_TOOL: dict[str, tuple[str, Callable[[dict[str, Any]], dict[str, Any]]]] = {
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


_ATTACHMENT_PROB = 0.3
_META_TURN_INDEX = 2


@dataclass(frozen=True)
class _RenderTurnOpts:
    sidechain: bool = False
    record: bool = True
    agent_id: str | None = None
    native_session: str | None = None


@dataclass(frozen=True)
class _MsgRenderCtx:
    base: dict[str, Any]
    ts: datetime
    record: bool
    native_session: str


class ClaudeRenderer:
    def __init__(self, rng: Rng, out: Rendered) -> None:
        self.rng = rng
        self.out = out

    def _base(self, p: SessionPlan, sidechain: bool = False) -> dict[str, Any]:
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

    def _render_user_msg(
        self,
        m: AMsg,
        ctx: _MsgRenderCtx,
        lines: list[str],
        prev: str | None,
    ) -> str | None:
        u = self.rng.uuid()
        line: dict[str, Any] = {
            **ctx.base,
            "parentUuid": prev,
            "type": "user",
            "message": {"role": "user", "content": m.text},
            "uuid": u,
            "timestamp": iso(ctx.ts),
            "promptId": self.rng.uuid(),
        }
        if m.meta:
            line["isMeta"] = True
        if m.summary:
            line["isCompactSummary"] = True
        lines.append(dumps(line))
        if ctx.record:
            self.out.add_id(m.key, f"claude_code:{ctx.native_session}:{u}")
        if not m.meta:
            prev = u
        if self.rng.random() < _ATTACHMENT_PROB and not m.meta:
            att = self.rng.uuid()
            lines.append(
                dumps(
                    {
                        **ctx.base,
                        "parentUuid": prev,
                        "type": "attachment",
                        "attachment": {"type": "edited_text_file", "filename": "notes.md"},
                        "uuid": att,
                        "timestamp": iso(ctx.ts),
                    }
                )
            )
            prev = att
        return prev

    def _build_assistant_blocks(self, m: AMsg) -> tuple[list[dict[str, Any]], list[str]]:
        blocks: list[dict[str, Any]] = []
        if m.thinking:
            blocks.append(
                {"type": "thinking", "thinking": m.thinking, "signature": self.rng.alnum(40)}
            )
        if m.text:
            blocks.append({"type": "text", "text": m.text})
        tool_ids: list[str] = []
        for tool in m.tools:
            name, conv = CLAUDE_TOOL[tool.kind]
            tid = "toolu_01" + self.rng.alnum(22)
            tool_ids.append(tid)
            blocks.append({"type": "tool_use", "id": tid, "name": name, "input": conv(tool.args)})
        return blocks, tool_ids

    def _render_tool_results(
        self,
        m: AMsg,
        ctx: _MsgRenderCtx,
        tool_meta: tuple[list[str], list[str]],
        lines: list[str],
        prev: str | None,
    ) -> tuple[str | None, datetime]:
        tool_ids, tool_lines = tool_meta
        ts = ctx.ts
        for i, tool in enumerate(m.tools):
            ts += timedelta(seconds=self.rng.randint(1, 20))
            u = self.rng.uuid()
            result_line = {
                **ctx.base,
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
                            "content": tool.result,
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
            lines.append(dumps(result_line))
            if ctx.record:
                self.out.add_id(tool.result_key, f"claude_code:{ctx.native_session}:{u}")
            if i == len(m.tools) - 1:
                prev = u
        return prev, ts

    def _render_assistant_msg(
        self,
        m: AMsg,
        ctx: _MsgRenderCtx,
        lines: list[str],
        prev: str | None,
    ) -> tuple[str | None, datetime]:
        msg_id = "msg_01" + self.rng.alnum(22)
        req = "req_011" + self.rng.alnum(21)
        blocks, tool_ids = self._build_assistant_blocks(m)
        tool_lines: list[str] = []
        text_uuid = None
        for b in blocks:
            u = self.rng.uuid()
            line = {
                **ctx.base,
                "parentUuid": prev,
                "type": "assistant",
                "uuid": u,
                "timestamp": iso(ctx.ts),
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
        if ctx.record and text_uuid:
            self.out.add_id(m.key, f"claude_code:{ctx.native_session}:{text_uuid}")
        return self._render_tool_results(m, ctx, (tool_ids, tool_lines), lines, prev)

    def render_turns(
        self,
        p: SessionPlan,
        turns: list[Turn],
        lines: list[str],
        prev: str | None,
        opts: _RenderTurnOpts | None = None,
    ) -> str | None:
        cfg = opts or _RenderTurnOpts()
        native_session = cfg.native_session or p.sid
        for turn in turns:
            ts = turn.ts
            for m in turn.msgs:
                ts += timedelta(seconds=self.rng.randint(5, 50))
                base = self._base(p, cfg.sidechain)
                if cfg.agent_id:
                    base["agentId"] = cfg.agent_id
                ctx = _MsgRenderCtx(
                    base=base, ts=ts, record=cfg.record, native_session=native_session
                )
                if m.role == "user":
                    prev = self._render_user_msg(m, ctx, lines, prev)
                else:
                    prev, ts = self._render_assistant_msg(m, ctx, lines, prev)
        return prev

    def last_prompt(self, p: SessionPlan, leaf: str | None, prompt: str) -> str:
        return dumps(
            {"type": "last-prompt", "lastPrompt": prompt[:60], "leafUuid": leaf, "sessionId": p.sid}
        )

    def _copy_resumed(self, p: SessionPlan, project: str, lines: list[str]) -> str | None:
        prev: str | None = None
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
        return prev

    def _append_compaction(
        self, p: SessionPlan, turn: Turn, lines: list[str], prev: str | None
    ) -> str | None:
        b = self.rng.uuid()
        missing = "compaction_missing_parent" in p.features
        logical = self.rng.uuid() if missing else prev
        base = self._base(p)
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
        summary = AMsg(
            "user",
            t(
                p.lang,
                f"Resumo da conversa anterior: trabalho em {p.repo.name}.",
                f"Summary of the previous conversation: work on {p.repo.name}.",
            ),
            summary=True,
        )
        return self.render_turns(p, [Turn([summary], turn.ts)], lines, b)

    def _render_subagent(self, p: SessionPlan, project: str) -> None:
        agent_id = self.rng.hex(16)
        sub_lines: list[str] = []
        sub_turns = [
            Turn(
                [
                    AMsg(
                        "user",
                        t(p.lang, "Investigue os testes lentos.", "Investigate the slow tests."),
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
        opts = _RenderTurnOpts(
            sidechain=True, agent_id=agent_id, native_session=f"{p.sid}--agent-{agent_id}"
        )
        self.render_turns(p, sub_turns, sub_lines, None, opts)
        self.out.files[f"{project}/{p.sid}/subagents/agent-{agent_id}.jsonl"] = (
            "\n".join(sub_lines) + "\n"
        ).encode()

    def _append_title_events(self, p: SessionPlan, idx: int, lines: list[str]) -> None:
        if idx != 0:
            return
        lines.append(dumps({"type": "ai-title", "aiTitle": p.title, "sessionId": p.sid}))
        if "custom_title" in p.features:
            custom = p.title + " (wip)"
            lines.append(dumps({"type": "custom-title", "customTitle": custom, "sessionId": p.sid}))

    def _append_mode_blob(
        self, p: SessionPlan, idx: int, lines: list[str], poison: dict[str, list[str]]
    ) -> None:
        if idx != 1:
            return
        lines.append(dumps({"type": "mode", "mode": "default", "sessionId": p.sid}))
        tok = poison.get("api_blob", [])
        blob_msg = {"role": "user", "content": "request payload"}
        if tok:
            blob_msg["content"] = f"request payload {tok.pop(0)}"
        blob = {
            "type": "api-request-blob",
            "hash": self.rng.hex(16),
            "message": blob_msg,
            "sessionId": p.sid,
        }
        lines.append(dumps(blob))

    def render(self, p: SessionPlan, poison: dict[str, list[str]]) -> None:
        lines: list[str] = []
        project = f"homes/claude/.claude/projects/{claude_slug(p.cwd)}"
        prev = self._copy_resumed(p, project, lines)
        stale_leaf = "stale_leaf" in p.features
        for idx, turn in enumerate(p.turns):
            if idx in p.discarded:
                fork_point = prev
                d_opts = _RenderTurnOpts(record=False)
                dprev = self.render_turns(p, p.discarded[idx], lines, fork_point, d_opts)
                lines.append(self.last_prompt(p, dprev, p.discarded[idx][0].msgs[0].text))
                prev = fork_point
            if "compaction" in p.features and idx == len(p.turns) // 2 and idx > 0:
                prev = self._append_compaction(p, turn, lines, prev)
            prev = self.render_turns(p, [turn], lines, prev)
            self._append_title_events(p, idx, lines)
            if not (idx == len(p.turns) - 1 and stale_leaf):
                lines.append(self.last_prompt(p, prev, turn.msgs[0].text))
            self._append_mode_blob(p, idx, lines, poison)
            if idx == _META_TURN_INDEX and "meta" in p.features:
                meta = AMsg(
                    "user", "<system-reminder>context refreshed</system-reminder>", meta=True
                )
                self.render_turns(p, [Turn([meta], turn.ts)], lines, prev)
        self.out.files[f"{project}/{p.sid}.jsonl"] = ("\n".join(lines) + "\n").encode()
        self.out.session_ids[p.sid] = f"claude_code:{p.sid}"
        if "subagent" in p.features:
            self._render_subagent(p, project)

    def render_side_file(self, p: SessionPlan, kind: str, poison_token: str, n: int) -> None:
        project = f"homes/claude/.claude/projects/{claude_slug(p.cwd)}"
        turn = Turn(
            Content(self.rng).poison_turn(p.repo, p.lang, poison_token), p.start - timedelta(days=1)
        )
        lines: list[str] = []
        self.render_turns(p, [turn], lines, None, _RenderTurnOpts(record=False))
        stamp = (p.start - timedelta(days=1)).strftime("%Y%m%dT%H%M%S")
        if kind == "orphaned":
            name = f"{p.sid}.orphaned-{stamp}-{n:02d}.jsonl"
        else:
            name = f"{p.sid}.jsonl.superseded-{stamp}"
        self.out.files[f"{project}/{name}"] = ("\n".join(lines) + "\n").encode()
