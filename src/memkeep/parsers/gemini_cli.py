"""Gemini CLI parser: current JSONL (append log with control records) and legacy ``.json``.

The file is always replayed from byte 0, mirroring ``chatRecordingService.ts`` (commit 1ae374fd):
``$rewindTo`` removes the target and everything after it (or everything when the target is
unknown), ``$patch`` updates/removes/reorders, ``$set`` merges metadata. Gemini session files
are small, so a full replay is cheap and keeps the semantics exact (DECISIONS D-020). Messages
removed by a rewind are kept as discarded (``is_active_branch = false``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from memkeep.models.canonical import Agent, ContentKind, Role
from memkeep.parsers.base import (
    IngestCursor,
    ParsedBatch,
    ParseWarning,
    RawMessage,
    RawSession,
    RawToolCall,
    SourceFile,
    as_dict,
    opt_str,
)
from memkeep.parsers.discovery import discover_gemini
from memkeep.parsers.jsonl_reader import fingerprints, read_jsonl, with_retry
from memkeep.timeutil import parse_ts

PARSER_VERSION = "1.0.0"
FORMAT_JSONL = "gemini-jsonl"
FORMAT_JSON = "gemini-json-legacy"


def _parts_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return _parts_text([content])
    parts = []
    if isinstance(content, list):
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict):
                if isinstance(p.get("text"), str):
                    parts.append(p["text"])
                elif "inlineData" in p or "fileData" in p:
                    parts.append("[file]")
    return "\n".join(parts)


def _result_text(result: Any) -> str:
    """``ToolCallRecord.result`` is a PartListUnion (often functionResponse parts)."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    items = result if isinstance(result, list) else [result]
    out = []
    for it in items:
        if isinstance(it, dict):
            fr = it.get("functionResponse")
            if isinstance(fr, dict):
                resp = fr.get("response")
                if isinstance(resp, dict):
                    val = resp.get("output", resp.get("content", resp))
                    out.append(val if isinstance(val, str) else json.dumps(val, ensure_ascii=False))
                    continue
            if isinstance(it.get("text"), str):
                out.append(it["text"])
                continue
        out.append(it if isinstance(it, str) else json.dumps(it, ensure_ascii=False))
    return "\n".join(out)


class _Replay:
    def __init__(self) -> None:
        self.meta: dict[str, Any] = {}
        self.order: dict[str, dict[str, Any]] = {}
        self.ever: dict[str, dict[str, Any]] = {}
        self.first_line: dict[str, int] = {}

    def message(self, rec: dict[str, Any], line_no: int) -> None:
        mid = rec["id"]
        self.order[mid] = rec  # re-setting an existing id keeps its position
        self.ever[mid] = rec
        self.first_line.setdefault(mid, line_no)

    def rewind_to(self, mid: str) -> None:
        if mid not in self.order:
            self.order.clear()
            return
        keys = list(self.order)
        for k in keys[keys.index(mid) :]:
            del self.order[k]

    def patch(self, p: dict[str, Any]) -> None:
        if isinstance(p.get("id"), str):
            self._single(p)
        for u in p.get("updates") or []:
            if isinstance(u, dict) and isinstance(u.get("id"), str):
                self._single(u)
        for rid in p.get("removeIds") or []:
            if isinstance(rid, str):
                self.order.pop(rid, None)
        if isinstance(p.get("orderIds"), list):
            ordered = [i for i in p["orderIds"] if isinstance(i, str) and i in self.order]
            oset = set(ordered)
            prefix = [(k, v) for k, v in self.order.items() if k not in oset]
            tail = [(k, self.order[k]) for k in ordered]
            self.order = dict(prefix + tail)

    def _single(self, p: dict[str, Any]) -> None:
        existing = self.order.get(p["id"])
        if existing is None:
            return
        if "content" in p and p["content"] is not None:
            existing["content"] = p["content"]
        if isinstance(p.get("toolCalls"), list) and existing.get("type") == "gemini":
            for tcp in p["toolCalls"]:
                if not isinstance(tcp, dict):
                    continue
                for tc in existing.get("toolCalls") or []:
                    if isinstance(tc, dict) and tc.get("id") == tcp.get("id") and "result" in tcp:
                        tc["result"] = tcp["result"]

    def set(self, s: dict[str, Any], line_no: int) -> None:
        if isinstance(s.get("messages"), list):
            self.order.clear()
            for m in s["messages"]:
                if isinstance(m, dict) and isinstance(m.get("id"), str):
                    self.message(m, line_no)
        self.meta.update({k: v for k, v in s.items() if k != "messages"})


class GeminiCliParser:
    agent = Agent.GEMINI_CLI
    parser_version = PARSER_VERSION

    def discover(self, roots: list[Path]) -> Iterable[SourceFile]:
        for f in (x for r in roots for x in discover_gemini(r)):
            if f.role not in ("main", "subagent"):
                continue
            st = f.path.stat()
            yield SourceFile(
                path=f.path,
                agent=self.agent,
                format="json" if f.path.suffix == ".json" else "jsonl",
                size_bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
                role="subagent" if f.role == "subagent" else "main",
            )

    def sniff(self, head: bytes) -> str | None:
        if b'"projectHash"' in head:
            return FORMAT_JSON if head.lstrip().startswith(b"{\n") else FORMAT_JSONL
        return None

    def parse(self, src: SourceFile, _cursor: IngestCursor | None) -> Iterator[ParsedBatch]:
        replay = _Replay()
        warnings: list[ParseWarning] = []
        if src.format == "json":
            raw = with_retry(src.path.read_bytes)
            new_cursor = IngestCursor(
                committed_offset=len(raw),
                content_sha256=hashlib.sha256(raw).hexdigest(),
                parser_version=PARSER_VERSION,
            )
            try:
                root = json.loads(raw)
            except ValueError:
                root = None
                warnings.append(ParseWarning(code="bad_json"))
            if isinstance(root, dict):
                replay.set(root, 1)
            fmt = FORMAT_JSON
            bytes_read = len(raw)
            full = True
        else:
            # always replay from the start; the cursor only tells whether anything changed
            state, lines = read_jsonl(src.path, None)
            for ln in lines:
                self._apply(replay, ln.obj, ln.line_no)
            warnings += state.warnings
            new_cursor = state.new_cursor.model_copy(update={"parser_version": PARSER_VERSION})
            fmt = FORMAT_JSONL
            bytes_read = state.bytes_read
            full = True
        yield self._batch(
            _GeminiBatchSpec(src, replay, fmt, new_cursor, full, warnings, bytes_read)
        )

    @staticmethod
    def _apply(r: _Replay, obj: dict[str, Any] | None, line_no: int) -> None:
        if obj is None:
            return
        if isinstance(obj.get("$rewindTo"), str):
            r.rewind_to(obj["$rewindTo"])
        elif isinstance(obj.get("$patch"), dict):
            r.patch(obj["$patch"])
        elif isinstance(obj.get("$set"), dict):
            r.set(obj["$set"], line_no)
        elif isinstance(obj.get("id"), str):
            r.message(obj, line_no)
        elif "sessionId" in obj and "projectHash" in obj:
            r.meta.update(obj)

    def _build_session(self, src: SourceFile, fmt: str, meta: dict[str, Any]) -> RawSession:
        native = str(meta.get("sessionId") or src.path.stem)
        parent = src.path.parent.name if src.role == "subagent" else None
        dirs = meta.get("directories")
        cwd = dirs[0] if isinstance(dirs, list) and dirs and isinstance(dirs[0], str) else None
        return RawSession(
            native_session_id=native,
            agent=self.agent,
            format_version=fmt,
            started_at=parse_ts(meta.get("startTime")),
            ended_at=parse_ts(meta.get("lastUpdated")),
            title=opt_str(meta.get("summary")),
            cwd=cwd,
            parent_native_session_id=parent,
            is_sidechain=parent is not None or meta.get("kind") == "subagent",
            project_hash=meta.get("projectHash")
            if isinstance(meta.get("projectHash"), str)
            else None,
        )

    @staticmethod
    def _gemini_tool_results(
        rec: dict[str, Any],
        mid: str,
        calls: list[RawToolCall],
        base: dict[str, Any],
    ) -> list[RawMessage]:
        out: list[RawMessage] = []
        raw_calls = rec.get("toolCalls") or []
        for i, call in enumerate(calls):
            if call.result is None:
                continue
            tc_raw = raw_calls[i]
            rbase = {
                **base,
                "ts": parse_ts(tc_raw.get("timestamp")) or base["ts"],
                "raw_type": "message/gemini#tool_result",
            }
            out.append(
                RawMessage(
                    native_id=f"{mid}#{call.call_id or i}",
                    role=Role.TOOL,
                    kind=ContentKind.TOOL_RESULT,
                    text=call.result,
                    tool_result_for=call.call_id,
                    parent_native_id=mid,
                    tool_calls=[
                        RawToolCall(
                            name="tool_result",
                            call_id=call.call_id,
                            result=call.result,
                            exit_code=_exit_code(tc_raw),
                        )
                    ],
                    **rbase,
                )
            )
        return out

    def _emit_record(
        self,
        mid: str,
        rec: dict[str, Any],
        base: dict[str, Any],
        prev_id: str | None,
    ) -> list[RawMessage]:
        t = rec.get("type")
        text = _parts_text(rec.get("content"))
        if t == "user":
            return [
                RawMessage(
                    native_id=mid,
                    role=Role.USER,
                    kind=ContentKind.TEXT,
                    text=text,
                    parent_native_id=prev_id,
                    **base,
                )
            ]
        if t == "gemini":
            calls = [
                RawToolCall(
                    name=str(tc.get("name", "")),
                    call_id=opt_str(tc.get("id")),
                    args=as_dict(tc.get("args")),
                    result=_result_text(tc.get("result")) if "result" in tc else None,
                )
                for tc in rec.get("toolCalls") or []
                if isinstance(tc, dict)
            ]
            kind = (
                ContentKind.TEXT
                if text.strip()
                else (ContentKind.TOOL_CALL if calls else ContentKind.META)
            )
            assistant_msg = RawMessage(
                native_id=mid,
                role=Role.ASSISTANT,
                kind=kind,
                text=text,
                tool_calls=calls,
                parent_native_id=prev_id,
                model=opt_str(rec.get("model")),
                **base,
            )
            return [assistant_msg, *self._gemini_tool_results(rec, mid, calls, base)]
        return [
            RawMessage(
                native_id=mid,
                role=Role.SYSTEM,
                kind=ContentKind.META,
                text=text,
                parent_native_id=prev_id,
                **base,
            )
        ]

    def _batch(self, spec: _GeminiBatchSpec) -> ParsedBatch:
        r = spec.replay
        sess = self._build_session(spec.src, spec.fmt, r.meta)
        msgs: list[RawMessage] = []
        position = {mid: i for i, mid in enumerate(r.order)}
        fallback = datetime.fromtimestamp(spec.src.mtime_ns / 1e9, UTC)
        prev_id: str | None = None
        for mid, rec in sorted(r.ever.items(), key=lambda kv: r.first_line[kv[0]]):
            active = mid in r.order
            ts = parse_ts(rec.get("timestamp")) or fallback
            order = position.get(mid, len(position) + r.first_line[mid])
            base: dict[str, Any] = {
                "session_native_id": sess.native_session_id,
                "ts": ts,
                "raw_type": f"message/{rec.get('type')}",
                "is_active_branch": active,
                "source_line": r.first_line[mid],
                "source_offset": order,
                "cwd": sess.cwd,
            }
            if sess.started_at is None or ts < sess.started_at:
                sess.started_at = ts
            if sess.ended_at is None or ts > sess.ended_at:
                sess.ended_at = ts
            msgs.extend(self._emit_record(mid, rec, base, prev_id))
            if active:
                prev_id = mid
        return ParsedBatch(
            sessions=[sess],
            messages=msgs,
            new_cursor=spec.cursor,
            full_reparse=spec.full,
            warnings=spec.warnings,
            bytes_read=spec.bytes_read,
            authoritative=True,
        )


@dataclass(frozen=True)
class _GeminiBatchSpec:
    src: SourceFile
    replay: _Replay
    fmt: str
    cursor: IngestCursor
    full: bool
    warnings: list[ParseWarning]
    bytes_read: int


def _exit_code(tc: dict[str, Any]) -> int | None:
    status = tc.get("status")
    if status == "error":
        return 1
    if status == "success":
        return 0
    return None


def gemini_unchanged(path: Path, cursor: IngestCursor | None) -> bool:
    """True when a JSONL session file is byte-identical up to the committed cursor and no larger."""
    if cursor is None or cursor.committed_offset <= 0:
        return False
    size = path.stat().st_size
    if size != cursor.committed_offset:
        return False
    with path.open("rb") as fh:
        head, tail = fingerprints(fh, size)
    return head == cursor.head_sha256 and tail == cursor.tail_sha256
