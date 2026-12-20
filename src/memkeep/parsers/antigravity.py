"""Antigravity CLI parser (v1): ``brain/<uuid>/.system_generated/logs/transcript_full.jsonl``.

The format is not documented (observed locally, docs/formats/antigravity.md). Each line is a
step: ``USER_INPUT``, ``PLANNER_RESPONSE`` (text, ``thinking``, ``tool_calls[{name,args}]``),
``GENERIC`` (the output of a tool call; one per call, in call order), ``EPHEMERAL_MESSAGE``,
``SYSTEM_MESSAGE``, ``CHECKPOINT`` and ``ERROR_MESSAGE``. Tool calls carry no id, so results
are paired with the pending calls of the previous planner step in FIFO order (D-031).

Session metadata (title, workspace, parent) lives in ``conversation_summaries.db``, which is
opened read-only (``mode=ro``) and never written. The repository is the first entry of
``workspace_uris`` (``file://`` URIs). Antigravity records no branch: ``branch_source`` stays
``unknown`` and the resolver may fill it from ``git HEAD`` at ingest time.

The transcript is replayed from byte 0 on every change (``authoritative``), like Gemini CLI:
files are small and FIFO pairing needs the whole sequence.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from memkeep.models.canonical import Agent, ContentKind, Role
from memkeep.parsers.base import (
    IngestCursor,
    ParsedBatch,
    ParseWarning,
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
from memkeep.parsers.discovery import discover_antigravity
from memkeep.parsers.jsonl_reader import read_jsonl
from memkeep.timeutil import parse_ts

PARSER_VERSION = "1.1.0"
FORMAT = "agy-transcript-jsonl"
SUMMARIES_DB = "conversation_summaries.db"
META_TYPES = {"EPHEMERAL_MESSAGE", "SYSTEM_MESSAGE", "CHECKPOINT"}


def uri_to_path(uri: str) -> str:
    """``file:///C:/x%20y`` → ``C:/x y``; ``file:///home/u`` → ``/home/u`` (case preserved)."""
    if not uri.startswith("file://"):
        return uri
    parsed = urlparse(uri)
    path = unquote(parsed.path)
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    if parsed.netloc and parsed.netloc != "localhost":
        path = f"//{parsed.netloc}{path}"
    return path


@dataclass
class Summary:
    title: str | None = None
    cwd: str | None = None
    parent: str | None = None
    last_modified: datetime | None = None


def summaries_db_for(transcript: Path) -> Path:
    """``<root>/brain/<uuid>/.system_generated/logs/transcript*.jsonl`` → ``<root>/<db>``."""
    return transcript.parents[4] / SUMMARIES_DB


def read_summary(db: Path, conversation_id: str) -> Summary | None:
    """Row of ``conversation_summaries`` for one conversation, read-only; ``None`` if absent."""
    if not db.is_file():
        return None
    uri = db.resolve().as_uri() + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=2)
    except sqlite3.Error:
        return None
    try:
        con.row_factory = sqlite3.Row
        row = con.execute(
            "SELECT * FROM conversation_summaries WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if row is None:
        return None
    keys = set(row.keys())
    cwd = None
    raw_uris = row["workspace_uris"] if "workspace_uris" in keys else None
    with contextlib.suppress(TypeError, ValueError):
        uris = json.loads(raw_uris) if isinstance(raw_uris, str) else None
        if isinstance(uris, list) and uris and isinstance(uris[0], str):
            cwd = uri_to_path(uris[0])
    return Summary(
        title=opt_str(row["title"]) if "title" in keys else None,
        cwd=cwd,
        parent=opt_str(row["parent_conversation_id"]) if "parent_conversation_id" in keys else None,
        last_modified=parse_ts(row["last_modified_time"]) if "last_modified_time" in keys else None,
    )


class AntigravityParser:
    agent = Agent.ANTIGRAVITY
    parser_version = PARSER_VERSION

    def discover(self, roots: list[Path]) -> Iterable[SourceFile]:
        for f in (x for r in roots for x in discover_antigravity(r)):
            if f.role != "main":
                continue  # the summaries db is read alongside each transcript
            st = f.path.stat()
            yield SourceFile(
                path=f.path,
                agent=self.agent,
                format="jsonl",
                size_bytes=st.st_size,
                mtime_ns=st.st_mtime_ns,
            )

    def sniff(self, head: bytes) -> str | None:
        if b'"step_index"' in head and b'"created_at"' in head:
            return FORMAT
        return None

    @staticmethod
    def _planner_message(
        rec: dict[str, Any],
        mid: str,
        text: str,
        base: dict[str, Any],
        pending: deque[tuple[str, RawToolCall]],
    ) -> RawMessage:
        calls = []
        for k, tc in enumerate(rec.get("tool_calls") or []):
            tcd = as_dict(tc)
            if not tcd:
                continue
            call = RawToolCall(
                name=as_str(tcd.get("name")),
                call_id=f"{mid}#{k}",
                args=as_dict(tcd.get("args")),
            )
            calls.append(call)
            pending.append((mid, call))
        thinking = as_str(rec.get("thinking"))
        if text.strip():
            kind = ContentKind.TEXT
        elif calls:
            kind, text = ContentKind.TOOL_CALL, ""
        elif thinking.strip():
            kind, text = ContentKind.THINKING, thinking
        else:
            kind = ContentKind.META
        return RawMessage(
            role=Role.ASSISTANT,
            kind=kind,
            text=text,
            tool_calls=calls,
            model=opt_str(rec.get("model")),
            **base,
        )

    @staticmethod
    def _tool_result_message(
        rec: dict[str, Any],
        text: str,
        base: dict[str, Any],
        pending: deque[tuple[str, RawToolCall]],
    ) -> RawMessage:
        call_mid, call = pending.popleft()
        exit_code = rec.get("exit_code")
        exit_code = exit_code if isinstance(exit_code, int) else None
        if exit_code is None and isinstance(rec.get("error"), (str, dict)):
            exit_code = 1
        call.result = text
        call.exit_code = exit_code
        base["parent_native_id"] = call_mid
        return RawMessage(
            role=Role.TOOL,
            kind=ContentKind.TOOL_RESULT,
            text=text,
            tool_result_for=call.call_id,
            tool_calls=[
                RawToolCall(
                    name="tool_result", call_id=call.call_id, result=text, exit_code=exit_code
                )
            ],
            **base,
        )

    def _parse_step(
        self,
        ln: Any,
        ctx: tuple[str, RawSession, datetime, deque[tuple[str, RawToolCall]], str | None],
        warnings: list[ParseWarning],
    ) -> tuple[RawMessage | None, str | None]:
        native, sess, fallback, pending, prev_id = ctx
        rec = ln.obj
        if rec is None:
            return None, prev_id
        step = rec.get("step_index")
        if not isinstance(step, int):
            warnings.append(ParseWarning(line=ln.line_no, code="no_step_index"))
            return None, prev_id
        t = as_str(rec.get("type"))
        ts = parse_ts(rec.get("created_at")) or fallback
        if sess.started_at is None or ts < sess.started_at:
            sess.started_at = ts
        if sess.ended_at is None or ts > sess.ended_at:
            sess.ended_at = ts
        mid = f"step-{step}"
        base: dict[str, Any] = {
            "native_id": mid,
            "session_native_id": native,
            "ts": ts,
            "raw_type": t or "<untyped>",
            "parent_native_id": prev_id,
            "source_line": ln.line_no,
            "source_offset": ln.offset,
            "cwd": sess.cwd,
        }
        text = as_str(rec.get("content"))
        if t == "USER_INPUT":
            pending.clear()
            return RawMessage(role=Role.USER, kind=ContentKind.TEXT, text=text, **base), mid
        if t == "PLANNER_RESPONSE":
            pending.clear()
            return self._planner_message(rec, mid, text, base, pending), mid
        if t == "GENERIC" and pending:
            return self._tool_result_message(rec, text, base, pending), mid
        if t not in META_TYPES and t not in ("GENERIC", "ERROR_MESSAGE"):
            warnings.append(ParseWarning(line=ln.line_no, code="unknown_type", detail=t))
        return RawMessage(role=Role.SYSTEM, kind=ContentKind.META, text=text, **base), mid

    def parse(self, src: SourceFile, _cursor: IngestCursor | None) -> Iterator[ParsedBatch]:
        state, lines = read_jsonl(src.path, None)  # always from byte 0 (see module docstring)
        native = src.path.parents[2].name
        summary = read_summary(summaries_db_for(src.path), native)
        warnings: list[ParseWarning] = []
        if summary is None:
            warnings.append(ParseWarning(code="no_summary", detail="conversation_summaries row"))
        fallback = datetime.fromtimestamp(src.mtime_ns / 1e9, UTC)
        sess = RawSession(
            native_session_id=native,
            agent=self.agent,
            format_version=FORMAT,
            title=summary.title if summary else None,
            cwd=summary.cwd if summary else None,
            parent_native_session_id=summary.parent if summary else None,
            is_sidechain=bool(summary and summary.parent),
        )
        msgs: list[RawMessage] = []
        usages: list[RawTokenUsage] = []
        pending: deque[tuple[str, RawToolCall]] = deque()
        prev_id: str | None = None
        for ln in lines:
            msg, prev_id = self._parse_step(
                ln, (native, sess, fallback, pending, prev_id), warnings
            )
            if msg is not None:
                msgs.append(msg)
            usage = self._token_usage(native, sess.is_sidechain, ln, fallback)
            if usage is not None:
                usages.append(usage)
        if (
            summary
            and summary.last_modified
            and (sess.ended_at is None or summary.last_modified > sess.ended_at)
        ):
            sess.ended_at = summary.last_modified
        yield ParsedBatch(
            sessions=[sess],
            messages=msgs,
            token_usage=usages,
            new_cursor=state.new_cursor.model_copy(update={"parser_version": PARSER_VERSION}),
            full_reparse=True,
            warnings=[*state.warnings, *warnings],
            bytes_read=state.bytes_read,
            authoritative=True,
        )

    @staticmethod
    def _token_usage(
        native: str, is_sidechain: bool, ln: Any, fallback: datetime
    ) -> RawTokenUsage | None:
        rec = ln.obj
        if rec is None or as_str(rec.get("type")) != "PLANNER_RESPONSE":
            return None
        step = rec.get("step_index")
        if not isinstance(step, int):
            return None
        inp = non_neg_int(rec.get("input_tokens"))
        cr = non_neg_int(rec.get("cache_read_tokens"))
        out = non_neg_int(rec.get("output_tokens"))
        if not (inp or cr or out):
            return None
        return RawTokenUsage(
            native_id=f"step-{step}",
            session_native_id=native,
            ts=parse_ts(rec.get("created_at")) or fallback,
            model=opt_str(rec.get("model")),
            is_sidechain=is_sidechain,
            input_tokens=inp,
            cache_read_tokens=cr,
            output_tokens=out,
            source_line=ln.line_no,
            source_offset=ln.offset,
        )
