"""Post-ingest branch resolution, deduplication, and session chunking helpers."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from memkeep.config import Settings
from memkeep.ingest.chunker import build_chunks
from memkeep.models.canonical import Agent, make_message_id
from memkeep.parsers.base import BranchControl
from memkeep.parsers.branching import NodeSpec, TurnItem, claude_active, codex_rollback, make_node
from memkeep.store.repo import Store
from memkeep.timeutil import to_iso, utcnow

MIN_DUPLICATE_SESSIONS = 2


def resolve_claude_branch(store: Store, sid: str, controls: list[BranchControl]) -> None:
    session = store.get_session(sid)
    if session is None:
        return
    leaf = session["leaf_message_id"]
    native = session["native_session_id"]
    for c in controls:
        if c.kind == "set_leaf" and c.native_id:
            leaf = make_message_id(Agent.CLAUDE_CODE, native, c.native_id)
    if leaf != session["leaf_message_id"]:
        store.set_leaf(sid, leaf)
    nodes = []
    for r in store.session_nodes(sid):
        calls = json.loads(r["tool_calls_json"]) if r["tool_calls_json"] else []
        nodes.append(
            make_node(
                NodeSpec(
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
        )
    res = claude_active(nodes, leaf, sidechain_session=bool(session["is_sidechain"]))
    store.set_active(res.active_ids, True)
    store.set_active(res.discarded_ids, False)


def dedupe_claude_sessions(store: Store, sid: str) -> set[str]:
    """Resumed sessions copy messages with the same uuid; the earliest session owns them."""
    rows = store.db.query(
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
    updates: list[tuple[int, str]] = []
    for members in groups.values():
        if len({m["session_id"] for m in members}) < MIN_DUPLICATE_SESSIONS:
            continue
        owner = min(members, key=lambda m: (m["started_at"], m["session_id"]))
        for m in members:
            want = 0 if m is owner else 1
            if m["inherited"] != want:
                updates.append((want, m["message_id"]))
                changed.add(m["session_id"])
    if updates:
        store.db.executemany("UPDATE messages SET inherited = ? WHERE message_id = ?", updates)
    return changed


def apply_codex_rollbacks(store: Store, sid: str, controls: list[BranchControl]) -> None:
    rollbacks = [c for c in controls if c.kind == "rollback_turns" and c.native_id]
    if not rollbacks:
        return
    rows = store.session_nodes(sid)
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
        for discarded in codex_rollback(items, event_order, c.count):
            active[discarded] = False
    store.set_active([k for k, v in active.items() if not v], False)


def rechunk_session(
    store: Store,
    settings: Settings,
    session_id: str,
    *,
    embed_model: str | None = None,
    on_chunks_removed: Callable[[list[str]], None] | None = None,
) -> tuple[int, int]:
    session = store.get_session(session_id)
    if session is None:
        return 0, 0
    rows = store.db.query(
        "SELECT * FROM messages WHERE session_id = ? "
        "ORDER BY source_offset, source_line, message_id",
        (session_id,),
    )
    chunks = build_chunks(
        dict(session),
        rows,
        max_tokens=settings.ingest.chunk_max_tokens,
        index_thinking=settings.ingest.index_thinking,
    )
    existing = {
        r[0]: (r[1], r[2])
        for r in store.db.query(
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
        store.delete_chunks(drop)
    if add:
        store.insert_chunks(add, embed_model)
    store.refresh_session_counts(session_id)
    if removed_active and on_chunks_removed:
        on_chunks_removed(removed_active)
    return len(add), len(drop)


def mark_chunks_for_reembed(store: Store, embed_model: str | None, chunk_ids: list[str]) -> None:
    if not embed_model or not chunk_ids:
        return
    now = to_iso(utcnow())
    with store.db.tx():
        store.db.executemany(
            "UPDATE chunks SET embedded_model = NULL WHERE chunk_id = ?",
            [(c,) for c in chunk_ids],
        )
        store.db.executemany(
            "INSERT OR IGNORE INTO embed_queue(chunk_rowid, model, enqueued_at) "
            "SELECT chunk_rowid, ?, ? FROM chunks WHERE chunk_id = ? AND is_active = 1",
            [(embed_model, now, c) for c in chunk_ids],
        )
