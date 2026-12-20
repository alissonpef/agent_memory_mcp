"""Ingestion pipeline: parse -> git/repo -> anti-echo -> redact -> store -> active branch -> chunk.

Each parsed batch is written in one transaction together with the cursor of its file (the cursor
only advances on the final batch), so a crash replays from the last committed byte and upserts
keep the result identical. Raw text exists only inside ``_apply_batch``: everything stored goes
through the Redactor first.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from memkeep.config import Settings
from memkeep.ingest.antiecho import AntiEcho
from memkeep.ingest.gitinfo import RepoResolver, SessionHints
from memkeep.ingest.rechunk import (
    apply_codex_rollbacks,
    dedupe_claude_sessions,
    mark_chunks_for_reembed,
    rechunk_session,
    resolve_claude_branch,
)
from memkeep.metrics import INGEST_LINES, METRICS, PARSE_ERRORS, REDACTIONS
from memkeep.models.canonical import Agent, ContentKind, make_message_id, make_session_id
from memkeep.models.guards import RedactedText, require_redacted
from memkeep.parsers.base import (
    AgentParser,
    BranchControl,
    IngestCursor,
    ParsedBatch,
    RawMessage,
    RawSession,
    RawTokenUsage,
    SourceFile,
)
from memkeep.parsers.gemini_cli import gemini_unchanged
from memkeep.parsers.jsonl_reader import FileBusyError
from memkeep.parsers.registry import enabled_parsers
from memkeep.parsers.tool_mapping import canonical_kind, extract_command, extract_paths
from memkeep.paths import AgentRoots
from memkeep.redact.engine import Finding, Redactor
from memkeep.store.repo import CursorCommit, FileMeta, FileRow, Store
from memkeep.timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

REDACT_MARGIN = 512  # raw chars kept past truncation so a straddling secret is seen whole


@dataclass(frozen=True)
class IngestOptions:
    """Optional embedding model and vector-cleanup callback for ``IngestPipeline``."""

    embed_model: str | None = None
    on_chunks_removed: Callable[[list[str]], None] | None = None


@dataclass
class IngestStats:
    files_seen: int = 0
    files_ingested: int = 0
    files_unchanged: int = 0
    files_error: int = 0
    files_skipped: int = 0
    sessions_touched: int = 0
    messages_upserted: int = 0
    chunks_inserted: int = 0
    chunks_deleted: int = 0
    redactions: int = 0
    warnings: int = 0
    bytes_read: int = 0
    lines: int = 0
    duration_s: float = 0.0
    errors: dict[str, str] = field(default_factory=dict)

    def add(self, other: IngestStats) -> None:
        for k, v in vars(other).items():
            if isinstance(v, int | float) and not isinstance(v, bool):
                setattr(self, k, getattr(self, k) + v)
        self.errors.update(other.errors)


@dataclass
class _FileCtx:
    file_id: int
    src: SourceFile
    agent: Agent
    touched: set[str] = field(default_factory=set)
    controls: dict[str, list[BranchControl]] = field(default_factory=lambda: defaultdict(list))
    seen: set[str] = field(default_factory=set)
    prev_ids: set[str] | None = None
    authoritative: bool = False
    stats: IngestStats = field(default_factory=IngestStats)
    start_lines: int = 0
    cursor: IngestCursor | None = None


def _cursor(row: FileRow) -> IngestCursor:
    return IngestCursor(
        committed_offset=row.committed_offset,
        committed_lines=row.committed_lines,
        head_sha256=row.head_sha256,
        tail_sha256=row.tail_sha256,
        parser_version=row.parser_version,
        content_sha256=row.content_sha256,
    )


class IngestPipeline:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        redactor: Redactor,
        *,
        parsers: dict[Agent, AgentParser] | None = None,
        options: IngestOptions | None = None,
    ) -> None:
        opts = options or IngestOptions()
        self.store = store
        self.settings = settings
        self.redactor = redactor
        self.parsers = parsers if parsers is not None else enabled_parsers(settings.sources)
        self.embed_model = opts.embed_model
        self.on_chunks_removed = opts.on_chunks_removed
        self.antiecho = AntiEcho(settings.ingest.antiecho_pattern)
        self.resolver = RepoResolver(
            store, default_confidential=settings.privacy.default_repo_confidential
        )
        self._echo: dict[str, set[str]] = {}

    def discover(self, roots: AgentRoots) -> Iterable[tuple[AgentParser, SourceFile]]:
        for agent, parser in self.parsers.items():
            agent_roots = roots.roots.get(agent, [])
            if not agent_roots:
                continue
            try:
                for src in parser.discover(agent_roots):
                    yield parser, src
            except OSError as exc:
                log.warning("discovery failed for %s: %s", agent.value, type(exc).__name__)

    def ingest_all(self, roots: AgentRoots, *, full: bool = False) -> IngestStats:
        t0 = time.perf_counter()
        total = IngestStats()
        for parser, src in self.discover(roots):
            total.add(self.ingest_file(parser, src, full=full))
        self.finish()
        total.duration_s = time.perf_counter() - t0
        return total

    def finish(self) -> None:
        """End of a scan round: merge orphan path repos and refresh moved chunks."""
        self.resolver.reconcile()
        moved, self.resolver.moved_chunks = self.resolver.moved_chunks, []
        if moved:
            mark_chunks_for_reembed(self.store, self.embed_model, moved)

    def _prepare_file(
        self, parser: AgentParser, src: SourceFile, *, full: bool, stats: IngestStats
    ) -> _FileCtx | None:
        path = str(src.path)
        if self.store.is_tombstoned("file", path):
            stats.files_skipped = 1
            return None
        row = self.store.get_file(path)
        version_changed = row is not None and row.parser_version != parser.parser_version
        if row is not None and not full and not version_changed and self._unchanged(row, src):
            stats.files_unchanged = 1
            return None
        cursor = None if (row is None or full or version_changed) else _cursor(row)
        if (
            cursor is not None
            and src.agent == Agent.GEMINI_CLI
            and src.format == "jsonl"
            and gemini_unchanged(src.path, cursor)
        ):
            if row is not None:
                self.store.set_file_status(row.file_id, "ok")
            stats.files_unchanged = 1
            return None
        file_id = self.store.upsert_file(
            FileMeta(
                path=path,
                agent=src.agent.value,
                fmt=src.format,
                parser_version=parser.parser_version,
                size=src.size_bytes,
                mtime_ns=src.mtime_ns,
            )
        )
        if cursor is None and row is not None:
            self.store.reset_file(file_id)
        ctx = _FileCtx(file_id=file_id, src=src, agent=src.agent, stats=stats, cursor=cursor)
        ctx.start_lines = cursor.committed_lines if cursor is not None else 0
        return ctx

    def ingest_file(
        self, parser: AgentParser, src: SourceFile, *, full: bool = False
    ) -> IngestStats:
        stats = IngestStats(files_seen=1)
        path = str(src.path)
        ctx = self._prepare_file(parser, src, full=full, stats=stats)
        if ctx is None:
            return stats
        try:
            for i, batch in enumerate(parser.parse(src, ctx.cursor)):
                with self.store.db.tx():
                    self._apply_batch(
                        ctx, batch, first=i == 0, parser_version=parser.parser_version
                    )
            with self.store.db.tx():
                self._post_process(ctx)
        except FileBusyError:
            self.store.mark_file_error(path, "busy")
            stats.files_error, stats.errors[path] = 1, "busy"
            return stats
        except Exception as exc:  # noqa: BLE001  # one bad file must never stop ingestion
            code = type(exc).__name__
            log.warning("ingest failed for a %s file: %s", src.agent.value, code)
            self.store.mark_file_error(path, code)
            stats.files_error, stats.errors[path] = 1, code
            METRICS.inc(PARSE_ERRORS, agent=src.agent.value, code=code)
            return stats
        stats.files_ingested = 1
        stats.sessions_touched = len(ctx.touched)
        METRICS.inc(INGEST_LINES, stats.lines, agent=src.agent.value)
        METRICS.inc(REDACTIONS, stats.redactions, agent=src.agent.value)
        return stats

    @staticmethod
    def _unchanged(row: FileRow, src: SourceFile) -> bool:
        return (
            row.status == "ok" and row.size_bytes == src.size_bytes and row.mtime_ns == src.mtime_ns
        )

    def _apply_batch(
        self, ctx: _FileCtx, batch: ParsedBatch, *, first: bool, parser_version: str
    ) -> None:
        if first and (batch.full_reparse or batch.authoritative):
            ctx.prev_ids = {
                r[0]
                for r in self.store.db.query(
                    "SELECT message_id FROM messages WHERE source_file_id = ?", (ctx.file_id,)
                )
            }
            ctx.authoritative = batch.authoritative
        sessions = {
            s.native_session_id: sid
            for s in batch.sessions
            if (sid := self._upsert_session(ctx, s, batch.messages))
        }
        msgs = [m for m in batch.messages if m.session_native_id in sessions]
        rows, events = self._message_rows(ctx, msgs)
        self.store.upsert_messages(rows)
        self.store.insert_redaction_events(events)
        usage_rows = self._token_usage_rows(
            ctx, [u for u in batch.token_usage if u.session_native_id in sessions]
        )
        self.store.upsert_token_usage(usage_rows)
        ctx.seen.update(r["message_id"] for r in rows)
        ctx.touched.update(r["session_id"] for r in rows)
        ctx.touched.update(sessions.values())
        for c in batch.controls:
            for sid in sessions.values():
                ctx.controls[sid].append(c)
        ctx.stats.messages_upserted += len(rows)
        ctx.stats.redactions += len(events)
        ctx.stats.warnings += len(batch.warnings)
        for w in batch.warnings:
            if w.code == "bad_json":
                METRICS.inc(PARSE_ERRORS, agent=ctx.agent.value, code="bad_json")
        ctx.stats.bytes_read += batch.bytes_read
        if batch.final:
            cur = batch.new_cursor
            ctx.stats.lines += max(0, cur.committed_lines - ctx.start_lines)
            self.store.commit_cursor(
                ctx.file_id,
                CursorCommit(
                    offset=cur.committed_offset,
                    lines=cur.committed_lines,
                    head=cur.head_sha256,
                    tail=cur.tail_sha256,
                    content_sha=cur.content_sha256,
                    parser_version=parser_version,
                    size=ctx.src.size_bytes,
                    mtime_ns=ctx.src.mtime_ns,
                    bad_lines=sum(1 for w in batch.warnings if w.code == "bad_json"),
                ),
            )

    def _upsert_session(self, ctx: _FileCtx, s: RawSession, msgs: list[RawMessage]) -> str | None:
        agent = s.agent
        sid = make_session_id(agent, s.native_session_id)
        if self.store.is_tombstoned("session", sid):
            return None
        mine = [m.ts for m in msgs if m.session_native_id == s.native_session_id]
        started = s.started_at or (min(mine) if mine else None) or utcnow()
        ended = s.ended_at or (max(mine) if mine else None)
        res = self.resolver.resolve(
            cwd=s.cwd,
            remote=s.git_remote,
            branch=s.git_branch,
            branch_source=s.branch_source,
            hints=SessionHints(commit=s.git_commit, project_hash=s.project_hash),
        )
        if res.repo_id and self.store.is_tombstoned("repo", res.repo_id):
            return None
        parent = (
            make_session_id(agent, s.parent_native_session_id)
            if s.parent_native_session_id
            else None
        )
        if parent:
            self.store.ensure_placeholder_session(
                parent, s.parent_native_session_id or "", agent.value, to_iso(started)
            )
        forked = (
            make_session_id(agent, s.forked_from_native_session_id)
            if s.forked_from_native_session_id
            else None
        )
        title = self.redactor.redact(s.title).text if s.title else None
        self.store.upsert_session(
            {
                "session_id": sid,
                "native_session_id": s.native_session_id,
                "agent": agent.value,
                "title": title,
                "started_at": to_iso(started),
                "ended_at": to_iso(ended) if ended else None,
                "cwd": s.cwd,
                "repo_id": res.repo_id,
                "git_branch": res.branch,
                "git_commit": res.commit,
                "branch_source": res.branch_source,
                "parent_session_id": parent,
                "forked_from_session_id": forked,
                "cli_version": s.cli_version,
                "format_version": s.format_version,
                "is_sidechain": int(s.is_sidechain),
            }
        )
        self.store.update_chunk_scope(sid, res.repo_id, res.branch)
        self.store.link_session_file(sid, ctx.file_id)
        return sid

    def _echo_set(self, session_id: str) -> set[str]:
        if session_id not in self._echo:
            self._echo[session_id] = self.store.echo_call_ids(session_id)
        return self._echo[session_id]

    def _redact(self, text: str, limit: int | None, events: list[Finding]) -> str:
        if limit is not None and len(text) > limit:
            r = self.redactor.redact(text[: limit + REDACT_MARGIN])
            out = str(r.text)[:limit] + f"\n[… truncated {len(text) - limit} chars]"
        else:
            r = self.redactor.redact(text)
            out = str(r.text)
        events.extend(r.findings)
        return out

    def _message_rows(
        self, ctx: _FileCtx, msgs: list[RawMessage]
    ) -> tuple[list[dict[str, Any]], list[tuple[str | None, str, str, str]]]:
        by_session: dict[str, list[RawMessage]] = defaultdict(list)
        for m in msgs:
            by_session[m.session_native_id].append(m)
        for native, group in by_session.items():
            self.antiecho.apply(group, self._echo_set(make_session_id(ctx.agent, native)))
        index_thinking = self.settings.ingest.index_thinking
        max_result = self.settings.ingest.max_tool_result_chars
        rows: list[dict[str, Any]] = []
        events: list[tuple[str | None, str, str, str]] = []
        for m in msgs:
            sid = make_session_id(ctx.agent, m.session_native_id)
            mid = make_message_id(ctx.agent, m.session_native_id, m.native_id)
            found: list[Finding] = []
            if m.kind == ContentKind.THINKING and not index_thinking:
                text = ""
            elif m.kind == ContentKind.TOOL_RESULT:
                text = self._redact(m.text, max_result, found)
            else:
                text = self._redact(m.text, None, found)
            events += [(mid, f.rule_id, f.fingerprint, "text") for f in found]
            n_found = len(found)
            calls = []
            for c in m.tool_calls:
                args, arg_findings = self.redactor.redact_json(c.args) if c.args else ({}, [])
                events += [(mid, f.rule_id, f.fingerprint, "tool_args") for f in arg_findings]
                n_found += len(arg_findings)
                echo = self.antiecho.is_echo_tool(c.name)
                calls.append(
                    {
                        "call_id": c.call_id,
                        "name": c.name,
                        "canonical_kind": canonical_kind(ctx.agent, c.name)
                        if c.name != "tool_result"
                        else "other",
                        "args_redacted": args,
                        "paths": extract_paths(c.name, args),
                        "command": extract_command(args),
                        "exit_code": c.exit_code,
                        **({"echo": True} if echo else {}),
                    }
                )
            rows.append(
                {
                    "message_id": mid,
                    "native_id": m.native_id,
                    "session_id": sid,
                    "parent_id": make_message_id(ctx.agent, m.session_native_id, m.parent_native_id)
                    if m.parent_native_id
                    else None,
                    "agent": ctx.agent.value,
                    "role": m.role.value,
                    "kind": m.kind.value,
                    "ts": to_iso(m.ts),
                    "text": require_redacted(RedactedText.trusted(text)),
                    "tool_calls_json": json.dumps(calls, ensure_ascii=False, separators=(",", ":"))
                    if calls
                    else None,
                    "tool_result_for": m.tool_result_for,
                    "api_message_id": m.api_message_id,
                    "is_active_branch": int(m.is_active_branch),
                    "is_sidechain": int(m.is_sidechain),
                    "inherited": int(m.inherited),
                    "model": m.model,
                    "cwd": m.cwd,
                    "git_branch": m.git_branch,
                    "raw_type": m.raw_type,
                    "source_file_id": ctx.file_id,
                    "source_line": m.source_line,
                    "source_offset": m.source_offset,
                    "redaction_count": n_found,
                }
            )
        return rows, events

    @staticmethod
    def _token_usage_rows(ctx: _FileCtx, usages: list[RawTokenUsage]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for u in usages:
            sid = make_session_id(ctx.agent, u.session_native_id)
            out.append(
                {
                    "usage_id": f"{sid}::{u.native_id}",
                    "session_id": sid,
                    "agent": ctx.agent.value,
                    "model": u.model,
                    "ts": to_iso(u.ts),
                    "is_sidechain": int(u.is_sidechain),
                    "input_tokens": u.input_tokens,
                    "cache_read_tokens": u.cache_read_tokens,
                    "cache_write_tokens": u.cache_write_tokens,
                    "output_tokens": u.output_tokens,
                    "reasoning_tokens": u.reasoning_tokens,
                    "source_file_id": ctx.file_id,
                    "source_line": u.source_line,
                    "source_offset": u.source_offset,
                }
            )
        return out

    def _post_process(self, ctx: _FileCtx) -> None:
        if ctx.prev_ids is not None:
            gone = ctx.prev_ids - ctx.seen
            if gone:
                ctx.touched.update(self.store.drop_vanished_messages(gone))
        rechunk = set(ctx.touched)
        for sid in sorted(ctx.touched):
            if ctx.agent == Agent.CLAUDE_CODE:
                resolve_claude_branch(self.store, sid, ctx.controls.get(sid, []))
                rechunk |= dedupe_claude_sessions(self.store, sid)
            elif ctx.agent == Agent.CODEX:
                apply_codex_rollbacks(self.store, sid, ctx.controls.get(sid, []))
        for sid in sorted(rechunk):
            added, removed = self.rechunk(sid)
            ctx.stats.chunks_inserted += added
            ctx.stats.chunks_deleted += removed

    def rechunk(self, session_id: str) -> tuple[int, int]:
        return rechunk_session(
            self.store,
            self.settings,
            session_id,
            embed_model=self.embed_model,
            on_chunks_removed=self.on_chunks_removed,
        )
