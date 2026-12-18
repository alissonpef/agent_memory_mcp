"""``select_segments``: windows of the active branch that may contain a decision (no LLM).

Signals (PRD 5.12, node 1): decision phrasing in PT/EN, an edit to a dependency/config file, or
a ``remember`` call. Each signal opens a window of up to ``WINDOW`` messages around it (context
before, a little after); overlapping windows merge as long as they stay within ``WINDOW``.
Only text-bearing messages enter a window, so the LLM sees prose, not tool dumps.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from memkeep.store.db import RowLike

WINDOW = 12
BEFORE = 8  # context kept before a signal; the rest of the window goes after it

SIGNAL_RX = re.compile(
    r"\b(vamos|decidi(mos)?|optamos|ficou decidido|trocar|migrar|substituir|não usar|"
    r"em vez de|instead of|switch(ed)? to|we('ll| will) use|decided|go with|deprecat|"
    r"decis(ion|ão|ao)\s*:|escolh|adot|replac(e|ed|ing)\b|passamos a|chose\b|chosen\b)\w*",
    re.IGNORECASE,
)
DEP_FILE_RX = re.compile(
    r"(^|[/\\])(pyproject\.toml|package\.json|Cargo\.toml|docker-compose[^/\\]*|[^/\\]*\.tf|"
    r"\.github[/\\]workflows[/\\][^/\\]+)$",
    re.IGNORECASE,
)
REMEMBER_RX = re.compile(r"(^|_)remember$")
TEXT_KINDS = ("text", "summary")


@dataclass
class Segment:
    message_ids: list[str]
    signals: list[str] = field(default_factory=list)


def message_signal(row: RowLike) -> str | None:
    """Why a stored message is a decision signal, or ``None``."""
    is_text = row["kind"] in TEXT_KINDS and row["role"] in ("user", "assistant")
    if is_text and SIGNAL_RX.search(row["text"] or ""):
        return "phrase"
    raw = row["tool_calls_json"]
    if raw:
        try:
            calls = json.loads(raw)
        except ValueError:
            calls = []
        for c in calls if isinstance(calls, list) else []:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "")
            if REMEMBER_RX.search(name):
                return "remember"
            if c.get("canonical_kind") == "file_edit" and any(
                isinstance(p, str) and DEP_FILE_RX.search(p) for p in c.get("paths") or []
            ):
                return "dep_file"
    return None


def select_segments(rows: Sequence[RowLike]) -> list[Segment]:
    """``rows``: messages of the active branch in conversation order."""
    texts = [r for r in rows if r["kind"] in TEXT_KINDS and r["role"] in ("user", "assistant")]
    pos = {r["message_id"]: i for i, r in enumerate(texts)}
    spans: list[tuple[int, int, str]] = []
    last_text = -1
    for r in rows:
        if r["message_id"] in pos:
            last_text = pos[r["message_id"]]
        sig = message_signal(r)
        if sig is None:
            continue
        # a tool-call signal is anchored on the closest text message before it
        anchor = pos.get(r["message_id"], max(last_text, 0))
        if not texts:
            break
        start = max(0, anchor - BEFORE)
        end = min(len(texts), start + WINDOW)
        spans.append((start, end, sig))
    segments: list[Segment] = []
    cur: tuple[int, int, list[str]] | None = None
    for start, end, sig in sorted(spans):
        if cur and start < cur[1] and max(end, cur[1]) - cur[0] <= WINDOW:
            cur = (cur[0], max(end, cur[1]), [*cur[2], sig])
            continue
        if cur:
            segments.append(Segment([t["message_id"] for t in texts[cur[0] : cur[1]]], cur[2]))
        cur = (start, end, [sig])
    if cur:
        segments.append(Segment([t["message_id"] for t in texts[cur[0] : cur[1]]], cur[2]))
    return segments
