"""Codex rollout parser (docs/formats/codex.md).

``native_id = item-{ordinal}`` (the ``ordinal`` field, else the 0-based line index). The first line
(``session_meta``) is always re-read, so incremental reads still know the session id, the
version-dependent user-text source (D-010) and the fork boundary.
"""

from __future__ import annotations

import json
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
    as_str,
    non_neg_int,
    opt_str,
)
from memkeep.parsers.discovery import discover_codex
from memkeep.parsers.jsonl_reader import JsonlLine, read_jsonl, with_retry
from memkeep.timeutil import parse_ts

PARSER_VERSION = "1.1.0"
FORMAT = "codex-rollout"
BATCH_LINES = 2000
USER_EVENT_MIN_VERSION = (0, 118)
_ROLLOUT_ID = re.compile(
    r"rollout-.*?-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
_INJECTED_PREFIXES = (
    "<environment_context>",
    "<user_instructions>",
    "# AGENTS.md instructions",
    "<permissions instructions>",
)


def _version_tuple(v: str | None) -> tuple[int, ...]:
    if not v:
        return ()
    out = []
    for part in v.split("."):
        m = re.match(r"\d+", part)
        if not m:
            break
        out.append(int(m.group()))
    return tuple(out)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and isinstance(c.get("text"), str):
                parts.append(c["text"])
    return "\n".join(parts)


def _output(payload: dict[str, Any]) -> tuple[str, int | None]:
    out = payload.get("output")
    if isinstance(out, dict):
        text = out.get("content") or out.get("output") or ""
        return str(text), None
    if not isinstance(out, str):
        return "", None
    try:
        obj = json.loads(out)
    except ValueError:
        return out, None
    if isinstance(obj, dict) and "output" in obj:
        meta = as_dict(obj.get("metadata"))
        code = meta.get("exit_code")
        return str(obj.get("output", "")), code if isinstance(code, int) else None
    return out, None


def read_session_meta(path: Path) -> dict[str, Any] | None:
    def _first() -> bytes:
        with path.open("rb") as fh:
            return fh.readline()

    raw = with_retry(_first)
    try:
        obj = json.loads(raw)
    except ValueError:
        return None
    if (
        isinstance(obj, dict)
        and obj.get("type") == "session_meta"
        and isinstance(obj.get("payload"), dict)
    ):
        return obj
    return None


class CodexParser:
    agent = Agent.CODEX
    parser_version = PARSER_VERSION

    def discover(self, roots: list[Path]) -> Iterable[SourceFile]:
        for f in (x for r in roots for x in discover_codex(r)):
            if f.role != "main":
                continue
            st = f.path.stat()
            yield SourceFile(
                path=f.path,
                agent=self.agent,
                format="json" if f.path.suffix == ".json" else "jsonl",
                size_bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
            )

    def sniff(self, head: bytes) -> str | None:
        return FORMAT if b'"session_meta"' in head else None

    def parse(self, src: SourceFile, cursor: IngestCursor | None) -> Iterator[ParsedBatch]:
        meta_line = read_session_meta(src.path)
        meta = meta_line["payload"] if meta_line else {}
        m = _ROLLOUT_ID.search(src.path.name)
        native = str(meta.get("id") or (m.group(1) if m else src.path.stem))
        version = opt_str(meta.get("cli_version"))
        user_from_event = _version_tuple(version) >= USER_EVENT_MIN_VERSION
        fork_k = meta.get("forked_from_ordinal_exclusive")
        fork_k = fork_k if isinstance(fork_k, int) and meta.get("forked_from_id") else None
        state, lines = read_jsonl(src.path, cursor)
        ctx: dict[str, Any] = {"model": None, "cwd": meta.get("cwd"), "last_total": None}
        pending: list[JsonlLine] = []
        first = True
        for ln in lines:
            pending.append(ln)
            if len(pending) >= BATCH_LINES:
                yield self._batch(
                    _CodexBatchSpec(
                        src,
                        native,
                        meta,
                        pending,
                        state,
                        ctx,
                        user_from_event,
                        fork_k,
                        first,
                        False,
                    )
                )
                pending, first = [], False
        yield self._batch(
            _CodexBatchSpec(
                src, native, meta, pending, state, ctx, user_from_event, fork_k, first, True
            )
        )

    def _session(self, native: str, meta: dict[str, Any], fork_k: int | None) -> RawSession:
        git = as_dict(meta.get("git"))
        branch = opt_str(git.get("branch"))
        return RawSession(
            native_session_id=native,
            agent=self.agent,
            format_version=FORMAT,
            started_at=parse_ts(meta.get("timestamp")),
            cwd=opt_str(meta.get("cwd")),
            git_branch=branch,
            git_commit=opt_str(git.get("commit_hash")),
            git_remote=git.get("repository_url")
            if isinstance(git.get("repository_url"), str)
            else None,
            branch_source="native" if branch else "unknown",
            forked_from_native_session_id=meta.get("forked_from_id")
            if isinstance(meta.get("forked_from_id"), str)
            else None,
            cli_version=meta.get("cli_version")
            if isinstance(meta.get("cli_version"), str)
            else None,
            fork_inherited_before=fork_k,
        )

    def _process_line(
        self,
        ln: JsonlLine,
        spec: _CodexBatchSpec,
        sess: RawSession,
        fallback: datetime,
        controls: list[BranchControl],
    ) -> RawMessage | None:
        obj = ln.obj
        if obj is None:
            return None
        raw_ordinal = obj.get("ordinal")
        ordinal: int = raw_ordinal if isinstance(raw_ordinal, int) else ln.line_no - 1
        nid = f"item-{ordinal}"
        ts = parse_ts(obj.get("timestamp")) or fallback
        if sess.ended_at is None or ts > sess.ended_at:
            sess.ended_at = ts
        if sess.started_at is None or ts < sess.started_at:
            sess.started_at = ts
        typ = obj.get("type")
        payload = as_dict(obj.get("payload"))
        ptype = payload.get("type")
        if typ == "turn_context":
            if isinstance(payload.get("model"), str):
                spec.ctx["model"] = payload["model"]
            if isinstance(payload.get("cwd"), str):
                spec.ctx["cwd"] = payload["cwd"]
            return None
        if typ == "event_msg" and ptype == "token_count":
            return None
        if typ == "event_msg" and ptype == "thread_rolled_back":
            n = payload.get("num_turns")
            controls.append(
                BranchControl(
                    kind="rollback_turns", native_id=nid, count=n if isinstance(n, int) else 0
                )
            )
            return None
        base: dict[str, Any] = {
            "native_id": nid,
            "session_native_id": spec.native,
            "ts": ts,
            "raw_type": f"{typ}/{ptype}" if ptype else str(typ),
            "inherited": spec.fork_k is not None and 0 < ordinal < spec.fork_k,
            "model": spec.ctx["model"],
            "cwd": spec.ctx["cwd"],
            "git_branch": sess.git_branch,
            "source_line": ln.line_no,
            "source_offset": ordinal,
        }
        return self._item(typ, ptype, payload, base, spec.user_from_event)

    @staticmethod
    def _usage_counts(
        last: dict[str, Any], total: dict[str, Any], prev_total: dict[str, Any] | None
    ) -> tuple[int, int, int, int, int]:
        keys = (
            "input_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "output_tokens",
            "reasoning_output_tokens",
        )
        if last:
            raw_in, cr, cw, out, reasoning = (non_neg_int(last.get(k)) for k in keys)
        elif prev_total:
            raw_in, cr, cw, out, reasoning = (
                max(0, non_neg_int(total.get(k)) - non_neg_int(prev_total.get(k))) for k in keys
            )
        else:
            raw_in, cr, cw, out, reasoning = (non_neg_int(total.get(k)) for k in keys)
        return max(0, raw_in - cr - cw), cr, cw, out, reasoning

    @classmethod
    def _token_usage(
        cls, ln: JsonlLine, spec: _CodexBatchSpec, fallback: datetime
    ) -> RawTokenUsage | None:
        obj = ln.obj
        payload = as_dict(obj.get("payload")) if obj and obj.get("type") == "event_msg" else {}
        info = as_dict(payload.get("info")) if payload.get("type") == "token_count" else {}
        if not info or obj is None:
            return None
        total = as_dict(info.get("total_token_usage"))
        prev_total = spec.ctx.get("last_total")
        if total and total == prev_total:
            return None  # Codex occasionally emits duplicate consecutive token_count snapshots
        last = as_dict(info.get("last_token_usage"))
        if total:
            spec.ctx["last_total"] = dict(total)
        if not last and not total:
            return None
        inp, cr, cw, out, reasoning = cls._usage_counts(last, total, prev_total)
        if not (inp or cr or cw or out or reasoning):
            return None
        raw_ordinal = obj.get("ordinal")
        ordinal: int = raw_ordinal if isinstance(raw_ordinal, int) else ln.line_no - 1
        return RawTokenUsage(
            native_id=f"tok-{ordinal}",
            session_native_id=spec.native,
            ts=parse_ts(obj.get("timestamp")) or fallback,
            model=opt_str(spec.ctx.get("model")),
            input_tokens=inp,
            cache_read_tokens=cr,
            cache_write_tokens=cw,
            output_tokens=out,
            reasoning_tokens=reasoning,
            source_line=ln.line_no,
            source_offset=ordinal,
        )

    def _batch(self, spec: _CodexBatchSpec) -> ParsedBatch:
        sess = self._session(spec.native, spec.meta, spec.fork_k)
        msgs: list[RawMessage] = []
        usages: list[RawTokenUsage] = []
        controls: list[BranchControl] = []
        fallback = datetime.fromtimestamp(spec.src.mtime_ns / 1e9, UTC)
        for ln in spec.lines:
            msg = self._process_line(ln, spec, sess, fallback, controls)
            if msg is not None:
                msgs.append(msg)
            else:
                usage = self._token_usage(ln, spec, fallback)
                if usage is not None:
                    usages.append(usage)
        state = spec.state
        cursor = (
            state.new_cursor.model_copy(update={"parser_version": PARSER_VERSION})
            if spec.final
            else None
        )
        warnings = list(state.warnings) if spec.final else []
        return ParsedBatch(
            sessions=[sess],
            messages=msgs,
            token_usage=usages,
            new_cursor=cursor or IngestCursor(parser_version=PARSER_VERSION),
            full_reparse=state.full_reparse and spec.first,
            controls=controls,
            warnings=warnings,
            bytes_read=state.bytes_read if spec.final else 0,
            final=spec.final,
        )

    @staticmethod
    def _tool_call_item(ptype: Any, p: dict[str, Any], base: dict[str, Any]) -> RawMessage:
        raw_args: Any = p.get("arguments") if ptype == "function_call" else p.get("input")
        if ptype == "local_shell_call":
            raw_args = p.get("action")
        args: dict[str, Any]
        if isinstance(raw_args, str):
            try:
                parsed = json.loads(raw_args)
                args = parsed if isinstance(parsed, dict) else {"input": raw_args}
            except ValueError:
                args = {"input": raw_args}
        else:
            args = raw_args if isinstance(raw_args, dict) else {}
        name = str(p.get("name") or ("local_shell" if ptype == "local_shell_call" else ""))
        call = RawToolCall(name=name, call_id=p.get("call_id"), args=args)
        return RawMessage(
            role=Role.ASSISTANT, kind=ContentKind.TOOL_CALL, text="", tool_calls=[call], **base
        )

    @staticmethod
    def _message_item(
        p: dict[str, Any], base: dict[str, Any], user_from_event: bool
    ) -> RawMessage | None:
        role = p.get("role")
        text = _content_text(p.get("content"))
        if role == "user":
            if user_from_event:
                return None
            kind = (
                ContentKind.META
                if text.lstrip().startswith(_INJECTED_PREFIXES)
                else ContentKind.TEXT
            )
            return RawMessage(role=Role.USER, kind=kind, text=text, **base)
        if role == "assistant":
            return RawMessage(role=Role.ASSISTANT, kind=ContentKind.TEXT, text=text, **base)
        return RawMessage(role=Role.SYSTEM, kind=ContentKind.META, text=text, **base)

    @staticmethod
    def _item(
        typ: Any, ptype: Any, p: dict[str, Any], base: dict[str, Any], user_from_event: bool
    ) -> RawMessage | None:
        out: RawMessage | None = None
        if typ == "response_item" and ptype == "message":
            return CodexParser._message_item(p, base, user_from_event)
        if typ == "event_msg" and ptype == "user_message" and user_from_event:
            text = as_str(p.get("message"))
            kind = (
                ContentKind.META
                if text.lstrip().startswith(_INJECTED_PREFIXES)
                else ContentKind.TEXT
            )
            return RawMessage(role=Role.USER, kind=kind, text=text, **base)
        if typ == "response_item" and ptype in (
            "function_call",
            "custom_tool_call",
            "local_shell_call",
        ):
            return CodexParser._tool_call_item(ptype, p, base)
        if typ == "response_item" and ptype in ("function_call_output", "custom_tool_call_output"):
            text, code = _output(p)
            call_id = opt_str(p.get("call_id"))
            call = RawToolCall(name="tool_result", call_id=call_id, result=text, exit_code=code)
            out = RawMessage(
                role=Role.TOOL,
                kind=ContentKind.TOOL_RESULT,
                text=text,
                tool_result_for=call_id,
                tool_calls=[call],
                **base,
            )
        elif typ == "response_item" and ptype == "reasoning":
            summary = p.get("summary")
            text = _content_text(summary) if isinstance(summary, list) else ""
            out = RawMessage(role=Role.ASSISTANT, kind=ContentKind.THINKING, text=text, **base)
        elif typ == "compacted":
            out = RawMessage(
                role=Role.SYSTEM, kind=ContentKind.SUMMARY, text=as_str(p.get("message")), **base
            )
        return out


@dataclass(frozen=True)
class _CodexBatchSpec:
    src: SourceFile
    native: str
    meta: dict[str, Any]
    lines: list[JsonlLine]
    state: Any
    ctx: dict[str, Any]
    user_from_event: bool
    fork_k: int | None
    first: bool
    final: bool
