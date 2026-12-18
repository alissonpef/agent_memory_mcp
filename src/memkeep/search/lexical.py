"""Safe FTS5 lexical search (PRD 5.9 "Query FTS5").

User input never reaches FTS5 syntax: every term is a double-quoted string (``"`` doubled),
terms are joined with ``OR``, and code identifiers add their parts (``getHandoff`` → ``get``,
``handoff``). ``bm25()`` is *smaller is better*, so results are ordered ascending.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from memkeep.store.db import Database, RowLike

_WORD_RE = re.compile(r"[\w$]+(?:[./:\-][\w$]+)*", re.UNICODE)
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_SPLIT_RE = re.compile(r"[./:\-_$]+")
MAX_TERMS = 32


def _fold(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    ).casefold()


MIN_TERM_LEN = 2


def query_terms(text: str) -> list[str]:
    """Distinct search terms (folded), identifiers first expanded into their parts."""
    out: dict[str, None] = {}
    for m in _WORD_RE.finditer(text):
        tok = m.group(0)
        candidates = [tok]
        if any(c in tok for c in "./:-_$") or any(c.isupper() for c in tok[1:]):
            for piece in _SPLIT_RE.split(tok):
                candidates.extend(_CAMEL_RE.findall(piece) or [piece])
        for c in candidates:
            f = _fold(c)
            if len(f) >= MIN_TERM_LEN or f.isdigit():
                out.setdefault(f, None)
    return list(out)[:MAX_TERMS]


def fts_query(text: str) -> str | None:
    terms = query_terms(text)
    if not terms:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


@dataclass
class ChunkFilter:
    repo_id: str | None = None
    branch: str | None = None
    agents: Sequence[str] = ()
    since: str | None = None
    until: str | None = None
    include_discarded: bool = False
    include_sidechains: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def filter_params(self) -> tuple[Any, ...]:
        agents_json = json.dumps(list(self.agents)) if self.agents else ""
        return (
            self.repo_id,
            self.repo_id,
            self.branch,
            self.branch,
            agents_json,
            agents_json,
            self.since,
            self.since,
            self.until,
            self.until,
            1 if self.include_discarded else 0,
            1 if self.include_sidechains else 0,
        )


@dataclass(frozen=True)
class DecisionFilter:
    """Scope filters for full-text decision search."""

    repo_id: str | None = None
    statuses: Sequence[str] = ("active",)
    branch: str | None = None
    limit: int = 10


def count_active_chunks(db: Database, flt: ChunkFilter) -> tuple[int, int]:
    """Return ``(total_active, embedded_active)`` matching ``flt``."""
    row = db.query_one(
        """SELECT COUNT(*), SUM(c.embedded_model IS NOT NULL) FROM chunks c
           WHERE (? IS NULL OR c.repo_id = ?)
             AND (? IS NULL OR c.branch = ?)
             AND (? = '' OR c.agent IN (SELECT value FROM json_each(?)))
             AND (? IS NULL OR c.ts_end >= ?)
             AND (? IS NULL OR c.ts_start <= ?)
             AND (? = 1 OR c.is_active = 1)
             AND (? = 1 OR c.is_sidechain = 0)
             AND c.is_active = 1""",
        flt.filter_params(),
    )
    return (int(row[0]), int(row[1] or 0)) if row else (0, 0)


def iter_active_chunks(db: Database, flt: ChunkFilter) -> Sequence[RowLike]:
    """Fetch active chunks matching ``flt`` without interpolation."""
    return db.query(
        """SELECT chunk_id, title, text, message_ids, ts_end FROM chunks c
           WHERE (? IS NULL OR c.repo_id = ?)
             AND (? IS NULL OR c.branch = ?)
             AND (? = '' OR c.agent IN (SELECT value FROM json_each(?)))
             AND (? IS NULL OR c.ts_end >= ?)
             AND (? IS NULL OR c.ts_start <= ?)
             AND (? = 1 OR c.is_active = 1)
             AND (? = 1 OR c.is_sidechain = 0)
             AND c.is_active = 1""",
        flt.filter_params(),
    )


def search_chunks(
    db: Database, query: str, flt: ChunkFilter, limit: int
) -> list[tuple[str, float]]:
    """``(chunk_id, bm25)`` best first."""
    match = fts_query(query)
    if match is None:
        return []
    rows = db.query(
        """SELECT c.chunk_id, bm25(chunks_fts, 2.0, 1.0, 1.5) AS score
            FROM chunks_fts JOIN chunks c ON c.chunk_rowid = chunks_fts.rowid
            WHERE chunks_fts MATCH ?
              AND (? IS NULL OR c.repo_id = ?)
              AND (? IS NULL OR c.branch = ?)
              AND (? = '' OR c.agent IN (SELECT value FROM json_each(?)))
              AND (? IS NULL OR c.ts_end >= ?)
              AND (? IS NULL OR c.ts_start <= ?)
              AND (? = 1 OR c.is_active = 1)
              AND (? = 1 OR c.is_sidechain = 0)
            ORDER BY score ASC, c.ts_end DESC LIMIT ?""",
        [match, *flt.filter_params(), limit],
    )
    return [(r[0], float(r[1])) for r in rows]


def search_decisions(db: Database, query: str, flt: DecisionFilter) -> list[tuple[str, float]]:
    """``(decision_id, bm25)`` best first."""
    match = fts_query(query)
    if match is None:
        return []
    rows = db.query(
        """SELECT d.decision_id, bm25(decisions_fts, 2.0, 1.0, 0.5, 1.0) AS score
            FROM decisions_fts JOIN decisions d ON d.decision_rowid = decisions_fts.rowid
            WHERE decisions_fts MATCH ?
              AND d.status IN (SELECT value FROM json_each(?))
              AND (? IS NULL OR d.repo_id = ?)
              AND (? IS NULL OR d.branch = ? OR d.branch IS NULL)
            ORDER BY score ASC, d.valid_from DESC LIMIT ?""",
        (
            match,
            json.dumps(list(flt.statuses)),
            flt.repo_id,
            flt.repo_id,
            flt.branch,
            flt.branch,
            flt.limit,
        ),
    )
    return [(r[0], float(r[1])) for r in rows]
