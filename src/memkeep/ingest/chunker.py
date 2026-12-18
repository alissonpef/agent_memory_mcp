"""Turn-based chunking (RF-09) and identifier decomposition for the FTS ``ident`` column.

A turn starts at each real user prompt and holds the answer, tool-call summaries and short tool
result heads that follow it. Turns above ``max_tokens`` are split into windows that overlap by one
message; a single message above the limit is split into parts. Active and discarded messages are
chunked separately (discarded chunks get ``is_active = 0``: lexical search with
``include_discarded`` only, never embedded). META, inherited (fork/resume copies) and, unless
enabled, THINKING messages are never chunked.

``chunk_id = sha1(session_id + first_message_id + last_message_id)[:20]`` (PRD 5.5); the n-th part
of a split message appends ``#n`` before hashing (DECISIONS D-022).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from memkeep.store.db import RowLike

TOOL_RESULT_HEAD = 400
IDENT_MAX_CHARS = 4000
CHARS_PER_TOKEN = 3.2  # conservative for PT/EN prose + code with the e5/bge tokenizers

_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*(?:[./:\-][\w$]+)*")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_SPLIT_RE = re.compile(r"[./:\-_$]+")


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN)) if text else 0


def _is_code_like(tok: str) -> bool:
    return (
        "_" in tok
        or any(c in tok for c in "./:$")
        or ("-" in tok and any(c.isdigit() for c in tok))
        or (any(c.isupper() for c in tok[1:]) and any(c.islower() for c in tok))
    )


MIN_IDENT_LEN = 3
MIN_IDENT_PART_LEN = 2


def ident_terms(text: str) -> str:
    """Code identifiers in ``text`` plus their parts: ``getHandoff`` → ``gethandoff get handoff``,
    ``src/memkeep/db.py`` → ``src/memkeep/db.py src memkeep db py``."""
    seen: dict[str, None] = {}
    size = 0
    for m in _IDENT_RE.finditer(text):
        tok = m.group(0)
        if len(tok) < MIN_IDENT_LEN or not _is_code_like(tok):
            continue
        parts = [tok.lower()]
        for piece in _SPLIT_RE.split(tok):
            parts.extend(p.lower() for p in _CAMEL_RE.findall(piece))
        for p in parts:
            if len(p) >= MIN_IDENT_PART_LEN and p not in seen:
                seen[p] = None
                size += len(p) + 1
                if size >= IDENT_MAX_CHARS:
                    return " ".join(seen)
    return " ".join(seen)


@dataclass
class _Unit:
    message_id: str
    text: str
    ts: str
    tokens: int
    is_prompt: bool


def _calls(raw: Any) -> list[dict[str, Any]]:
    if not raw:
        return []
    data = json.loads(raw) if isinstance(raw, str) else raw
    return [c for c in data if isinstance(c, dict)]


def render_message(row: RowLike, *, index_thinking: bool) -> str:
    kind, role, text = row["kind"], row["role"], (row["text"] or "").strip()
    if kind == "meta" or (kind == "thinking" and not index_thinking):
        return ""
    if kind == "tool_result":
        calls = _calls(row["tool_calls_json"])
        code = calls[0].get("exit_code") if calls else None
        head = text[:TOOL_RESULT_HEAD] + ("…" if len(text) > TOOL_RESULT_HEAD else "")
        label = "result" if code is None else f"result exit={code}"
        return f"{label}: {head}" if head else ""
    lines: list[str] = []
    if text:
        prefix = {"user": "user", "assistant": "assistant", "system": "system"}.get(role, role)
        if kind == "summary":
            prefix = "summary"
        elif kind == "thinking":
            prefix = "thinking"
        lines.append(f"{prefix}: {text}")
    for c in _calls(row["tool_calls_json"]):
        if c.get("echo"):
            continue
        desc = f"tool {c.get('name', '')}"
        if c.get("command"):
            desc += f" $ {c['command']}"
        elif c.get("paths"):
            desc += " " + ", ".join(c["paths"][:5])
        lines.append(desc)
    return "\n".join(lines)


def _units(rows: Iterable[RowLike], index_thinking: bool) -> list[_Unit]:
    out = []
    for r in rows:
        text = render_message(r, index_thinking=index_thinking)
        if not text:
            continue
        out.append(
            _Unit(
                message_id=r["message_id"],
                text=text,
                ts=r["ts"],
                tokens=estimate_tokens(text),
                is_prompt=r["role"] == "user" and r["kind"] == "text",
            )
        )
    return out


def _turns(units: list[_Unit]) -> list[list[_Unit]]:
    turns: list[list[_Unit]] = []
    for u in units:
        if u.is_prompt or not turns:
            turns.append([u])
        else:
            turns[-1].append(u)
    return turns


def _windows(turn: list[_Unit], max_tokens: int) -> list[tuple[list[_Unit], str | None, int]]:
    """``(units, text_override, part)``: windows overlapping by one message, parts for giants."""
    if sum(u.tokens for u in turn) <= max_tokens:
        return [(turn, None, 0)]
    out: list[tuple[list[_Unit], str | None, int]] = []
    i = 0
    while i < len(turn):
        u = turn[i]
        if u.tokens > max_tokens:
            step = int(max_tokens * CHARS_PER_TOKEN)
            for part, start in enumerate(range(0, len(u.text), step)):
                out.append(([u], u.text[start : start + step], part))
            i += 1
            continue
        window, total, j = [u], u.tokens, i + 1
        while (
            j < len(turn) and turn[j].tokens <= max_tokens and total + turn[j].tokens <= max_tokens
        ):
            window.append(turn[j])
            total += turn[j].tokens
            j += 1
        out.append((window, None, 0))
        if j >= len(turn):
            break
        # overlap: the next window starts with the last message of this one
        i = j - 1 if len(window) > 1 and turn[j].tokens + window[-1].tokens <= max_tokens else j
    return out


def chunk_id(session_id: str, first: str, last: str, part: int = 0) -> str:
    key = f"{session_id}{first}{last}" + (f"#{part}" if part else "")
    return hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()[:20]


def _title(turn: list[_Unit], fallback: str | None) -> str | None:
    for u in turn:
        if u.is_prompt:
            first = u.text.removeprefix("user: ").strip().splitlines()[0] if u.text.strip() else ""
            return first[:120] or fallback
    return fallback


def build_chunks(
    session: Mapping[str, Any],
    rows: Sequence[RowLike],
    *,
    max_tokens: int,
    index_thinking: bool = False,
) -> list[dict[str, Any]]:
    """Chunk rows of one session (ordered). ``session`` needs session_id, agent, repo_id,
    git_branch, title, is_sidechain. Rows need the ``messages`` columns."""
    out: list[dict[str, Any]] = []
    eligible = [r for r in rows if not r["inherited"]]
    for active in (True, False):
        subset = [r for r in eligible if bool(r["is_active_branch"]) is active]
        for turn in _turns(_units(subset, index_thinking)):
            title = _title(turn, session.get("title"))
            for window, override, part in _windows(turn, max_tokens):
                text = override if override is not None else "\n".join(u.text for u in window)
                ids = [u.message_id for u in window]
                out.append(
                    {
                        "chunk_id": chunk_id(session["session_id"], ids[0], ids[-1], part),
                        "session_id": session["session_id"],
                        "repo_id": session.get("repo_id"),
                        "branch": session.get("git_branch"),
                        "agent": session["agent"],
                        "ts_start": min(u.ts for u in window),
                        "ts_end": max(u.ts for u in window),
                        "message_ids": json.dumps(ids),
                        "title": title,
                        "text": text,
                        "ident": ident_terms(text),
                        "is_active": int(active),
                        "is_sidechain": int(bool(session.get("is_sidechain"))),
                        "token_estimate": estimate_tokens(text),
                        "content_sha256": hashlib.sha256(
                            f"{title}\x00{text}\x00{active}".encode()
                        ).hexdigest(),
                    }
                )
    # parts/overlaps can in theory collide only on identical (first, last, part): keep first
    unique: dict[str, dict[str, Any]] = {}
    for c in out:
        unique.setdefault(c["chunk_id"], c)
    return list(unique.values())
