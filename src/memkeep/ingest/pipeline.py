"""Ingestion pipeline: parse → git/repo → anti-echo → redact → store → active branch → chunk.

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
from memkeep.ingest.chunker import build_chunks
from memkeep.ingest.gitinfo import RepoResolver
from memkeep.metrics import INGEST_LINES, METRICS, PARSE_ERRORS, REDACTIONS
from memkeep.models.canonical import Agent, ContentKind, make_message_id, make_session_id
from memkeep.models.guards import require_redacted
from memkeep.parsers.base import (
    AgentParser,
    BranchControl,
    IngestCursor,
    ParsedBatch,
    RawMessage,
    RawSession,
    SourceFile,
)
from memkeep.parsers.branching import TurnItem, claude_active, codex_rollback, make_node
from memkeep.parsers.gemini_cli import gemini_unchanged
from memkeep.parsers.jsonl_reader import FileBusyError
from memkeep.parsers.tool_mapping import canonical_kind, extract_command, extract_paths
from memkeep.paths import AgentRoots
from memkeep.redact.engine import Finding, Redactor
from memkeep.store.repo import FileRow, Store
from memkeep.timeutil import to_iso, utcnow

log = logging.getLogger(__name__)

REDACT_MARGIN = 512  # raw chars kept past the truncation point so a straddling secret is seen whole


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
    errors: dict[str, str] = field(default_factory=dict)  # path -> error code (never content)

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
    prev_ids: set[str] | None = None  # set on full reparse: ids that must reappear
    authoritative: bool = False
    stats: IngestStats = field(default_factory=IngestStats)
    start_lines: int = 0


class IngestPipeline:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        redactor: Redactor,
        *,
        parsers: dict[Agent, AgentParser] | None = None,
        embed_model: str | None = None,
        on_chunks_removed: Callable[[list[str]], None] | None = None,
    ) -> None:
        from memkeep.parsers.registry import enabled_parsers

        self.store = store
        self.settings = settings
        self.redactor = redactor
        self.parsers = parsers if parsers is not None else enabled_parsers(settings.sources)
        self.embed_model = embed_model
        self.on_chunks_removed = on_chunks_removed
        self.antiecho = AntiEcho(settings.ingest.antiecho_pattern)
        self.resolver = RepoResolver(
            store, default_confidential=settings.privacy.default_repo_confidential
        )
        self._echo: dict[str, set[str]] = {}

    # ------------------------------------------------------------------ public API
    def discover(self, roots: AgentRoots) -> Iterable[tuple[AgentParser, SourceFile]]:
        for agent, parser in self.parsers.items():
            agent_roots = roots.roots.get(agent, [])
            if not agent_roots:
                continue
            try:
                for src in parser.discover(agent_roots):
                    yield parser, src
            except OSError as exc:  # a root vanished or is unreadable: skip the agent this round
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
            self._reembed(moved)

    def ingest_file(
        self, parser: AgentParser, src: SourceFile, *, full: bool = False
    ) -> IngestStats:
        stats = IngestStats(files_seen=1)
        path = str(src.path)
        if self.store.is_tombstoned("file", path):
            stats.files_skipped = 1
            return stats
        row = self.store.get_file(path)
        version_changed = row is not None and row.parser_version != parser.parser_version
        if row is not None and not full and not version_changed and self._unchanged(row, src):
            stats.files_unchanged = 1
            return stats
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
            return stats
        file_id = self.store.upsert_file(
            path=path,
            agent=src.agent.value,
            fmt=src.format,
            parser_version=parser.parser_version,
            size=src.size_bytes,
            mtime_ns=src.mtime_ns,
        )
        if cursor is None and row is not None:
            self.store.reset_file(file_id)
        ctx = _FileCtx(file_id=file_id, src=src, agent=src.agent)
        ctx.stats = stats
        ctx.start_lines = cursor.committed_lines if cursor is not None else 0
        try:
            for i, batch in enumerate(parser.parse(src, cursor)):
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
        except Exception as exc:  # one bad file must never stop the ingestion
            code = type(exc).__name__
            log.warning("ingest failed for a %s file: %s", src.agent.value, code)
            self.store.mark_file_error(path, code)
            stats.files_error, stats.errors[path] = 1, code
            METRICS.inc(PARSE_ERRORS, agent=src.agent.value, code=code)
            return stats
        stats.files_ingested = 1
        stats.sessions_touched = len(ctx.touched)
        agent = src.agent.value
        METRICS.inc(INGEST_LINES, stats.lines, agent=agent)
        METRICS.inc(REDACTIONS, stats.redactions, agent=agent)
        return stats

    # ------------------------------------------------------------------ batches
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
        sessions: dict[str, str] = {}
        for s in batch.sessions:
            sid = self._upsert_session(ctx, s, batch.messages)
            if sid:
                sessions[s.native_session_id] = sid
        msgs = [m for m in batch.messages if m.session_native_id in sessions]
        rows, events = self._message_rows(ctx, msgs)
        self.store.upsert_messages(rows)
        self.store.insert_redaction_events(events)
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
                offset=cur.committed_offset,
                lines=cur.committed_lines,
                head=cur.head_sha256,
                tail=cur.tail_sha256,
                content_sha=cur.content_sha256,
                parser_version=parser_version,
                size=ctx.src.size_bytes,
                mtime_ns=ctx.src.mtime_ns,
                bad_lines=sum(1 for w in batch.warnings if w.code == "bad_json"),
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
            commit=s.git_commit,
            project_hash=s.project_hash,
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
                arg_findings: list[Finding] = []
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
                    "text": require_redacted(_trusted(text)),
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

    # ------------------------------------------------------------------ post-processing
    def _post_process(self, ctx: _FileCtx) -> None:
        if ctx.prev_ids is not None:
            gone = ctx.prev_ids - ctx.seen
            if gone:
                ctx.touched.update(self.store.drop_vanished_messages(gone))
        rechunk = set(ctx.touched)
        for sid in sorted(ctx.touched):
            if ctx.agent == Agent.CLAUDE_CODE:
                self._claude_branch(sid, ctx.controls.get(sid, []))
                rechunk |= self._claude_dedupe(sid)
            elif ctx.agent == Agent.CODEX:
                self._codex_rollbacks(sid, ctx.controls.get(sid, []))
        for sid in sorted(rechunk):
            added, removed = self.rechunk(sid)
            ctx.stats.chunks_inserted += added
            ctx.stats.chunks_deleted += removed

    def _claude_branch(self, sid: str, controls: list[BranchControl]) -> None:
        session = self.store.get_session(sid)
        if session is None:
            return
        leaf = session["leaf_message_id"]
        native = session["native_session_id"]
        for c in controls:
            if c.kind == "set_leaf" and c.native_id:
                leaf = make_message_id(Agent.CLAUDE_CODE, native, c.native_id)
        if leaf != session["leaf_message_id"]:
            self.store.set_leaf(sid, leaf)
        nodes = []
        for r in self.store.session_nodes(sid):
            calls = json.loads(r["tool_calls_json"]) if r["tool_calls_json"] else []
            nodes.append(
                make_node(
                    id=r["message_id"],
                    parent=r["parent_id"],
                    order=r["source_offset"] or 0,
                    raw_type=r["raw_type"],
                    role=r["role"],
                    kind=r["kind"],
                    is_sidechain=bool(r["is_sidechain"]),
                    api_message_id=r["api_message_id"],
                    tool_call_ids=[c.get("call_id") for c in calls],
                    tool_result_for=r["tool_result_for"],
                )
            )
        res = claude_active(nodes, leaf, sidechain_session=bool(session["is_sidechain"]))
        self.store.set_active(res.active_ids, True)
        self.store.set_active(res.discarded_ids, False)

    def _claude_dedupe(self, sid: str) -> set[str]:
        """Resumed sessions copy messages with the same uuid: the earliest session owns them,
        copies elsewhere are ``inherited`` (kept for the graph, never chunked)."""
        rows = self.store.db.query(
            """SELECT m.message_id, m.native_id, m.session_id, m.inherited, s.started_at
               FROM messages m JOIN sessions s ON s.session_id = m.session_id
               WHERE m.agent = 'claude_code' AND m.native_id IN
                     (SELECT native_id FROM messages
                      WHERE session_id = ? AND raw_type IN ('user','assistant'))
               AND m.raw_type IN ('user','assistant')""",
            (sid,),
        )
        groups: dict[str, list[Any]] = defaultdict(list)
        for r in rows:
            groups[r["native_id"]].append(r)
        changed: set[str] = set()
        for members in groups.values():
            if len({m["session_id"] for m in members}) < 2:
                continue
            owner = min(members, key=lambda m: (m["started_at"], m["session_id"]))
            for m in members:
                want = 0 if m is owner else 1
                if m["inherited"] != want:
                    self.store.db.execute(
                        "UPDATE messages SET inherited = ? WHERE message_id = ?",
                        (want, m["message_id"]),
                    )
                    changed.add(m["session_id"])
        return changed

    def _codex_rollbacks(self, sid: str, controls: list[BranchControl]) -> None:
        rollbacks = [c for c in controls if c.kind == "rollback_turns" and c.native_id]
        if not rollbacks:
            return
        rows = self.store.session_nodes(sid)
        active = {r["message_id"]: bool(r["is_active_branch"]) for r in rows}
        for c in rollbacks:
            event_order = int((c.native_id or "item-0").rsplit("-", 1)[-1])
            items = [
                TurnItem(
                    id=r["message_id"],
                    order=r["source_offset"] or 0,
                    is_user_turn=r["role"] == "user" and r["kind"] == "text",
                    active=active[r["message_id"]],
                )
                for r in rows
            ]
            for d in codex_rollback(items, event_order, c.count):
                active[d] = False
        self.store.set_active([k for k, v in active.items() if not v], False)

    def rechunk(self, session_id: str) -> tuple[int, int]:
        session = self.store.get_session(session_id)
        if session is None:
            return 0, 0
        rows = self.store.db.query(
            "SELECT * FROM messages WHERE session_id = ? "
            "ORDER BY source_offset, source_line, message_id",
            (session_id,),
        )
        chunks = build_chunks(
            dict(session),
            rows,
            max_tokens=self.settings.ingest.chunk_max_tokens,
            index_thinking=self.settings.ingest.index_thinking,
        )
        existing = {
            r[0]: (r[1], r[2])
            for r in self.store.db.query(
                "SELECT chunk_id, content_sha256, is_active FROM chunks WHERE session_id = ?",
                (session_id,),
            )
        }
        new = {c["chunk_id"]: c for c in chunks}
        drop = [
            cid
            for cid, (sha, _) in existing.items()
            if cid not in new or new[cid]["content_sha256"] != sha
        ]
        add = [
            c
            for cid, c in new.items()
            if cid not in existing or existing[cid][0] != c["content_sha256"]
        ]
        removed_active = [cid for cid in drop if existing[cid][1]]
        if drop:
            self.store.delete_chunks(drop)
        if add:
            self.store.insert_chunks(add, self.embed_model)
        self.store.refresh_session_counts(session_id)
        if removed_active and self.on_chunks_removed:
            self.on_chunks_removed(removed_active)
        return len(add), len(drop)

    def _reembed(self, chunk_ids: list[str]) -> None:
        if not self.embed_model:
            return
        now = to_iso(utcnow())
        with self.store.db.tx():
            self.store.db.executemany(
                "UPDATE chunks SET embedded_model = NULL WHERE chunk_id = ?",
                [(c,) for c in chunk_ids],
            )
            self.store.db.executemany(
                "INSERT OR IGNORE INTO embed_queue(chunk_rowid, model, enqueued_at) "
                "SELECT chunk_rowid, ?, ? FROM chunks WHERE chunk_id = ? AND is_active = 1",
                [(self.embed_model, now, c) for c in chunk_ids],
            )


def _cursor(row: FileRow) -> IngestCursor:
    return IngestCursor(
        committed_offset=row.committed_offset,
        committed_lines=row.committed_lines,
        head_sha256=row.head_sha256,
        tail_sha256=row.tail_sha256,
        parser_version=row.parser_version,
        content_sha256=row.content_sha256,
    )


def _trusted(text: str) -> Any:
    from memkeep.models.guards import RedactedText

    return RedactedText.trusted(text)
