"""Active-branch algorithms (PRD 3.1.2 with DECISIONS D-001..D-004, Codex rollback, forks).

Pure functions over lightweight ``Node`` records, so they run the same on a freshly parsed file
and on the rows already stored for a session (incremental ingestion).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from memkeep.parsers.base import ActiveBranchResult, RawMessage

CONVERSATIONAL = frozenset({"user", "assistant"})
COMPACT_BOUNDARY = "system/compact_boundary"


@dataclass(frozen=True)
class Node:
    id: str
    parent: str | None
    order: int
    raw_type: str
    is_sidechain: bool = False
    is_meta: bool = False
    api_message_id: str | None = None
    tool_use_ids: tuple[str, ...] = ()
    tool_result_for: str | None = None


def make_node(
    *,
    id: str,
    parent: str | None,
    order: int,
    raw_type: str,
    role: str,
    kind: str,
    is_sidechain: bool = False,
    api_message_id: str | None = None,
    tool_call_ids: Iterable[str | None] = (),
    tool_result_for: str | None = None,
) -> Node:
    """Node from canonical fields. ``isMeta`` user lines (stored as ``kind=meta``) are not
    conversational (D-004); tool results are user lines and stay conversational."""
    return Node(
        id=id,
        parent=parent,
        order=order,
        raw_type=raw_type,
        is_sidechain=is_sidechain,
        is_meta=raw_type == "user" and role == "user" and kind == "meta",
        api_message_id=api_message_id,
        tool_use_ids=tuple(t for t in tool_call_ids if t) if raw_type == "assistant" else (),
        tool_result_for=tool_result_for,
    )


def nodes_from_raw(messages: Iterable[RawMessage]) -> list[Node]:
    """Nodes keyed by native ids (tests and single-file use)."""
    return [
        make_node(
            id=m.native_id,
            parent=m.parent_native_id,
            order=m.source_offset if m.source_offset is not None else i,
            raw_type=m.raw_type,
            role=str(m.role),
            kind=str(m.kind),
            is_sidechain=m.is_sidechain,
            api_message_id=m.api_message_id,
            tool_call_ids=[c.call_id for c in m.tool_calls],
            tool_result_for=m.tool_result_for,
        )
        for i, m in enumerate(messages)
    ]


def _is_conv(n: Node, sidechain_session: bool) -> bool:
    return (
        n.raw_type in CONVERSATIONAL and not n.is_meta and (sidechain_session or not n.is_sidechain)
    )


def claude_active(
    nodes: Iterable[Node], leaf_hint: str | None, *, sidechain_session: bool = False
) -> ActiveBranchResult:
    """Active branch of one Claude Code session.

    1. leaf = ``leaf_hint`` (``leafUuid`` of the last ``last-prompt``) if present, else the last
       conversational node in file order.
    2. D-003: if the leaf has descendants, advance to the latest conversational descendant.
    3. Walk ancestors via ``parent``. Attachments stay in the chain (D-001). A compact boundary
       whose logical parent is missing bridges to the last conversational node before it (D-002).
    4. Sibling closure to a fixed point: same API ``message.id`` as an active assistant node, or a
       ``tool_result`` for an active ``tool_use``.
    """
    by_id: dict[str, Node] = {}
    for n in nodes:
        by_id.setdefault(n.id, n)
    if not by_id:
        return ActiveBranchResult(method="claude:empty")
    ordered = sorted(by_id.values(), key=lambda n: n.order)
    conv = [n for n in ordered if _is_conv(n, sidechain_session)]
    children: dict[str, list[Node]] = defaultdict(list)
    for n in ordered:
        if n.parent:
            children[n.parent].append(n)

    flags: list[str] = []
    if leaf_hint and leaf_hint in by_id:
        leaf: Node | None = by_id[leaf_hint]
        method = "claude:last_prompt"
    else:
        leaf = conv[-1] if conv else None
        method = "claude:last_node"
    if leaf is None:
        return ActiveBranchResult(discarded_ids={n.id for n in conv}, method="claude:no_leaf")

    # D-003: stale leaf
    stack, desc = [leaf.id], []
    seen = {leaf.id}
    while stack:
        for ch in children.get(stack.pop(), []):
            if ch.id not in seen:
                seen.add(ch.id)
                desc.append(ch)
                stack.append(ch.id)
    desc_conv = [d for d in desc if _is_conv(d, sidechain_session)]
    if desc_conv:
        leaf = max(desc_conv, key=lambda n: n.order)
        flags.append("stale_leaf")

    active: set[str] = set()
    cur: Node | None = leaf
    while cur is not None and cur.id not in active:
        active.add(cur.id)
        pid = cur.parent
        if pid and pid in by_id:
            cur = by_id[pid]
            continue
        if cur.raw_type == COMPACT_BOUNDARY:
            # D-002: bridge over a compaction whose logical parent no longer exists
            before = [
                n for n in conv if n.order < cur.order and not n.is_sidechain and n.id not in active
            ]
            if before:
                flags.append("compaction_bridge")
                cur = before[-1]
                continue
        cur = None

    # sibling closure
    changed = True
    while changed:
        changed = False
        api_ids = {
            by_id[i].api_message_id
            for i in active
            if by_id[i].raw_type == "assistant" and by_id[i].api_message_id
        }
        tool_ids = {t for i in active for t in by_id[i].tool_use_ids}
        for n in ordered:
            if n.id in active or not n.parent or n.parent not in active:
                continue
            if (n.api_message_id and n.api_message_id in api_ids) or (
                n.tool_result_for and n.tool_result_for in tool_ids
            ):
                active.add(n.id)
                changed = True

    graph_nodes = {
        n.id for n in ordered if n.raw_type in CONVERSATIONAL or n.raw_type == COMPACT_BOUNDARY
    }
    if flags:
        method += "+" + "+".join(sorted(set(flags)))
    return ActiveBranchResult(
        active_ids=active,
        discarded_ids=graph_nodes - active,
        leaf_id=leaf.id,
        method=method,
    )


@dataclass(frozen=True)
class TurnItem:
    id: str
    order: int
    is_user_turn: bool  # a real user prompt (starts a turn)
    active: bool = True


def codex_rollback(items: Iterable[TurnItem], event_order: int, num_turns: int) -> set[str]:
    """Ids dropped by ``ThreadRolledBack{num_turns}`` at ``event_order``.

    Mirrors ``history.drop_last_n_user_turns(n)``: the last ``n`` active user turns before the
    event are removed together with everything after the first of them, up to the event.
    """
    if num_turns <= 0:
        return set()
    before = sorted((i for i in items if i.order < event_order and i.active), key=lambda i: i.order)
    users = [i for i in before if i.is_user_turn]
    if not users:
        return set()
    cut = users[-num_turns] if num_turns <= len(users) else users[0]
    return {i.id for i in before if i.order >= cut.order}
