"""Claude Code JSONL parser (docs/formats/claude_code.md).

One file = one session. Lines are read incrementally; the active branch is resolved afterwards
over all stored nodes of the session (``branching.claude_active``), so a rewind detected in a
later append also deactivates messages ingested earlier.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from memkeep.models.canonical import Agent, ContentKind, Role
from memkeep.parsers.base import (
    BranchControl,
    IngestCursor,
    ParsedBatch,
    RawMessage,
    RawSession,
    RawTokenUsage,
    RawToolCall,
    SourceFile,
    as_dict,
    non_neg_int,
    opt_str,
)
from memkeep.parsers.discovery import discover_claude
from memkeep.parsers.jsonl_reader import JsonlLine, read_jsonl
from memkeep.timeutil import parse_ts

PARSER_VERSION = "1.1.0"
FORMAT = "claude-jsonl"
BATCH_LINES = 2000
_EXIT_RE = re.compile(r"^\s*Exit code[: ]+(-?\d+)", re.IGNORECASE)
_SUBAGENT_RE = re.compile(r"^agent-(.+)\.jsonl$")


def session_ids_for(path: Path) -> tuple[str, str | None]:
    """``(native_session_id, parent_native_session_id)`` from the file location."""
    m = _SUBAGENT_RE.match(path.name)
    if m and path.parent.name == "subagents":
        parent = path.parent.parent.name
        return f"{parent}--agent-{m.group(1)}", parent
    return path.stem, None


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text" and isinstance(b.get("text"), str):
                    parts.append(b["text"])
                elif b.get("type") == "image":
                    parts.append("[image]")
            elif isinstance(b, str):
                parts.append(b)
        return "\n".join(parts)
    return ""


def _ts(obj: dict[str, Any], fallback: datetime) -> datetime:
    return parse_ts(obj.get("timestamp")) or fallback


@dataclass(frozen=True)
class _BatchSpec:
    native: str
    parent: str | None
    lines: list[JsonlLine]
    state: Any
    fallback: datetime
    first: bool
    final: bool


def _exit_code(block: dict[str, Any], text: str, is_shell: bool) -> int | None:
    m = _EXIT_RE.match(text)
    if m:
        return int(m.group(1))
    if block.get("is_error"):
        return 1
    return 0 if is_shell else None


class ClaudeCodeParser:
    agent = Agent.CLAUDE_CODE
    parser_version = PARSER_VERSION

    def discover(self, roots: list[Path]) -> Iterable[SourceFile]:
        for f in (x for r in roots for x in discover_claude(r)):
            if f.role not in ("main", "subagent"):
                continue
            st = f.path.stat()
            yield SourceFile(
                path=f.path,
                agent=self.agent,
                format="jsonl",
                size_bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
                role="subagent" if f.role == "subagent" else "main",
            )

    def sniff(self, head: bytes) -> str | None:
        return FORMAT if b'"sessionId"' in head and b'"type"' in head else None

    def parse(self, src: SourceFile, cursor: IngestCursor | None) -> Iterator[ParsedBatch]:
        native, parent = session_ids_for(src.path)
        state, lines = read_jsonl(src.path, cursor)
        fallback = datetime.fromtimestamp(src.mtime_ns / 1e9, UTC)
        pending: list[JsonlLine] = []
        first = True
        for line in lines:
            pending.append(line)
            if len(pending) >= BATCH_LINES:
                yield self._batch(
                    _BatchSpec(native, parent, pending, state, fallback, first, False)
                )
                pending, first = [], False
        yield self._batch(_BatchSpec(native, parent, pending, state, fallback, first, True))

    # ------------------------------------------------------------------------------------
    def _batch(self, spec: _BatchSpec) -> ParsedBatch:
        sess = RawSession(
            native_session_id=spec.native,
            agent=self.agent,
            format_version=FORMAT,
            parent_native_session_id=spec.parent,
            is_sidechain=spec.parent is not None,
        )
        msgs: list[RawMessage] = []
        usages: list[RawTokenUsage] = []
        controls: list[BranchControl] = []
        titles: dict[str, str] = {}
        last_ts = spec.fallback
        for ln in spec.lines:
            last_ts = self._handle_line(spec, sess, ln, last_ts, (msgs, usages, controls, titles))
        if "custom" in titles or "ai" in titles:
            sess.title = titles.get("custom") or titles.get("ai")
        cursor = (
            spec.state.new_cursor.model_copy(update={"parser_version": PARSER_VERSION})
            if spec.final
            else None
        )
        return ParsedBatch(
            sessions=[sess],
            messages=msgs,
            token_usage=usages,
            new_cursor=cursor or IngestCursor(parser_version=PARSER_VERSION),
            full_reparse=spec.state.full_reparse and spec.first,
            controls=controls,
            warnings=list(spec.state.warnings) if spec.final else [],
            bytes_read=spec.state.bytes_read if spec.final else 0,
            final=spec.final,
        )

    def _handle_line(  # internal batch accumulator
        self,
        spec: _BatchSpec,
        sess: RawSession,
        ln: JsonlLine,
        last_ts: datetime,
        out: tuple[list[RawMessage], list[RawTokenUsage], list[BranchControl], dict[str, str]],
    ) -> datetime:
        obj = ln.obj
        if obj is None:
            return last_ts
        msgs, usages, controls, titles = out
        t = obj.get("type")
        if t == "last-prompt":
            if isinstance(obj.get("leafUuid"), str):
                controls.append(BranchControl(kind="set_leaf", native_id=obj["leafUuid"]))
            return last_ts
        if t == "ai-title" and isinstance(obj.get("aiTitle"), str):
            titles["ai"] = obj["aiTitle"]
            return last_ts
        if t == "custom-title" and isinstance(obj.get("customTitle"), str):
            titles["custom"] = obj["customTitle"]
            return last_ts
        if not isinstance(obj.get("uuid"), str):
            return last_ts  # api-request*, mode, file-history-*, ...: never persisted
        ts = _ts(obj, last_ts)
        self._session_fields(sess, obj, ts)
        msgs.append(self._message(spec.native, obj, ts, ln))
        usage = self._token_usage(spec.native, spec.parent is not None, obj, ts, ln)
        if usage is not None:
            usages.append(usage)
        return ts

    @staticmethod
    def _token_usage(
        native: str, is_subagent: bool, obj: dict[str, Any], ts: datetime, ln: JsonlLine
    ) -> RawTokenUsage | None:
        if obj.get("type") != "assistant":
            return None
        msg = as_dict(obj.get("message"))
        raw = as_dict(msg.get("usage"))
        if not raw:
            return None
        inp = non_neg_int(raw.get("input_tokens"))
        cr = non_neg_int(raw.get("cache_read_input_tokens"))
        cw = non_neg_int(raw.get("cache_creation_input_tokens"))
        out = non_neg_int(raw.get("output_tokens"))
        if not (inp or cr or cw or out):
            return None
        # Deduplicate streaming/content-block chunks by Claude's message.id.
        key = opt_str(msg.get("id")) or str(obj["uuid"])
        return RawTokenUsage(
            native_id=f"msg-{key}",
            session_native_id=native,
            ts=ts,
            model=opt_str(msg.get("model")),
            is_sidechain=is_subagent or bool(obj.get("isSidechain")),
            input_tokens=inp,
            cache_read_tokens=cr,
            cache_write_tokens=cw,
            output_tokens=out,
            source_line=ln.line_no,
            source_offset=ln.offset,
        )

    @staticmethod
    def _session_fields(sess: RawSession, obj: dict[str, Any], ts: datetime) -> None:
        if sess.started_at is None or ts < sess.started_at:
            sess.started_at = ts
        if sess.ended_at is None or ts > sess.ended_at:
            sess.ended_at = ts
        cwd = obj.get("cwd")
        if isinstance(cwd, str) and cwd and sess.cwd is None:
            sess.cwd = cwd
        br = obj.get("gitBranch")
        if isinstance(br, str) and br and br != "HEAD":
            sess.git_branch = br
            sess.branch_source = "native"
        v = obj.get("version")
        if isinstance(v, str):
            sess.cli_version = v
        ff = obj.get("forkedFrom")
        if isinstance(ff, dict) and isinstance(ff.get("sessionId"), str):
            sess.forked_from_native_session_id = ff["sessionId"]

    def _message(self, native: str, obj: dict[str, Any], ts: datetime, ln: JsonlLine) -> RawMessage:
        t = str(obj.get("type"))
        raw_type = f"system/{obj['subtype']}" if t == "system" and obj.get("subtype") else t
        parent = obj.get("parentUuid")
        if raw_type == "system/compact_boundary" and not parent:
            parent = obj.get("logicalParentUuid")
        base: dict[str, Any] = {
            "native_id": obj["uuid"],
            "session_native_id": native,
            "ts": ts,
            "raw_type": raw_type,
            "parent_native_id": parent if isinstance(parent, str) else None,
            "is_sidechain": bool(obj.get("isSidechain")),
            "inherited": isinstance(obj.get("forkedFrom"), dict),
            "cwd": opt_str(obj.get("cwd")),
            "git_branch": opt_str(obj.get("gitBranch")),
            "source_line": ln.line_no,
            "source_offset": ln.offset,
        }
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else None
        if t == "user" and msg is not None:
            return self._user(base, obj, msg)
        if t == "assistant" and msg is not None:
            return self._assistant(base, msg)
        if raw_type == "system/compact_boundary":
            return RawMessage(role=Role.SYSTEM, kind=ContentKind.META, text="", **base)
        # attachments and other uuid-bearing lines: graph-only nodes (D-001)
        return RawMessage(role=Role.SYSTEM, kind=ContentKind.META, text="", structural=True, **base)

    @staticmethod
    def _user(base: dict[str, Any], obj: dict[str, Any], msg: dict[str, Any]) -> RawMessage:
        content = msg.get("content")
        if isinstance(content, list):
            results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
            if results:
                texts = []
                for b in results:
                    texts.append(_text_of(b.get("content")))
                first = results[0]
                text = "\n".join(x for x in texts if x)
                return RawMessage(
                    role=Role.TOOL,
                    kind=ContentKind.TOOL_RESULT,
                    text=text,
                    tool_result_for=first.get("tool_use_id"),
                    tool_calls=[
                        RawToolCall(
                            name="tool_result",
                            call_id=first.get("tool_use_id"),
                            result=text,
                            exit_code=_exit_code(first, text, is_shell=True)
                            if isinstance(obj.get("toolUseResult"), dict)
                            and "stdout" in obj["toolUseResult"]
                            else (1 if first.get("is_error") else None),
                        )
                    ],
                    **base,
                )
        text = _text_of(content)
        if obj.get("isMeta"):
            kind = ContentKind.META
        elif obj.get("isCompactSummary"):
            kind = ContentKind.SUMMARY
        else:
            kind = ContentKind.TEXT
        return RawMessage(role=Role.USER, kind=kind, text=text, **base)

    @staticmethod
    def _assistant(base: dict[str, Any], msg: dict[str, Any]) -> RawMessage:
        content = msg.get("content")
        blocks = content if isinstance(content, list) else [{"type": "text", "text": content}]
        texts, thinking, calls = [], [], []
        for b in blocks:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text" and isinstance(b.get("text"), str):
                texts.append(b["text"])
            elif bt == "thinking" and isinstance(b.get("thinking"), str):
                thinking.append(b["thinking"])
            elif bt == "tool_use":
                calls.append(
                    RawToolCall(
                        name=str(b.get("name", "")),
                        call_id=b.get("id"),
                        args=as_dict(b.get("input")),
                    )
                )
        if texts:
            kind, text = ContentKind.TEXT, "\n".join(texts)
        elif calls:
            kind, text = ContentKind.TOOL_CALL, ""
        elif thinking:
            kind, text = ContentKind.THINKING, "\n".join(thinking)
        else:
            kind, text = ContentKind.META, ""
        return RawMessage(
            role=Role.ASSISTANT,
            kind=kind,
            text=text,
            tool_calls=calls,
            api_message_id=opt_str(msg.get("id")),
            model=opt_str(msg.get("model")),
            **base,
        )
