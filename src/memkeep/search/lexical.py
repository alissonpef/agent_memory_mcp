"""Safe FTS5 lexical search (PRD 5.9 "Query FTS5").

User input never reaches FTS5 syntax: every term is a double-quoted string (``"`` doubled),
terms are joined with ``OR``, and code identifiers add their parts (``getHandoff`` → ``get``,
``handoff``). ``bm25()`` is *smaller is better*, so results are ordered ascending.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from memkeep.store.db import Database

_WORD_RE = re.compile(r"[\w$]+(?:[./:\-][\w$]+)*", re.UNICODE)
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_SPLIT_RE = re.compile(r"[./:\-_$]+")
MAX_TERMS = 32

CHUNK_BM25 = "bm25(chunks_fts, 2.0, 1.0, 1.5)"  # title, text, ident
DECISION_BM25 = "bm25(decisions_fts, 2.0, 1.0, 0.5, 1.0)"  # title, statement, rationale, topic


def _fold(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    ).casefold()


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
            if len(f) >= 2 or f.isdigit():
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

    def sql(self, alias: str = "c") -> tuple[str, list[Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if self.repo_id is not None:
            conds.append(f"{alias}.repo_id = ?")
            params.append(self.repo_id)
        if self.branch is not None:
            conds.append(f"{alias}.branch = ?")
            params.append(self.branch)
        if self.agents:
            conds.append(f"{alias}.agent IN ({', '.join('?' for _ in self.agents)})")
            params.extend(self.agents)
        if self.since:
            conds.append(f"{alias}.ts_end >= ?")
            params.append(self.since)
        if self.until:
            conds.append(f"{alias}.ts_start <= ?")
            params.append(self.until)
        if not self.include_discarded:
            conds.append(f"{alias}.is_active = 1")
        if not self.include_sidechains:
            conds.append(f"{alias}.is_sidechain = 0")
        return (" AND ".join(conds) or "1=1"), params


def search_chunks(
    db: Database, query: str, flt: ChunkFilter, limit: int
) -> list[tuple[str, float]]:
    """``(chunk_id, bm25)`` best first."""
    match = fts_query(query)
    if match is None:
        return []
    where, params = flt.sql("c")
    rows = db.query(
        f"""SELECT c.chunk_id, {CHUNK_BM25} AS score
            FROM chunks_fts JOIN chunks c ON c.chunk_rowid = chunks_fts.rowid
            WHERE chunks_fts MATCH ? AND {where}
            ORDER BY score ASC, c.ts_end DESC LIMIT ?""",
        [match, *params, limit],
    )
    return [(r[0], float(r[1])) for r in rows]


def search_decisions(
    db: Database,
    query: str,
    *,
    repo_id: str | None,
    statuses: Sequence[str],
    branch: str | None,
    limit: int,
) -> list[tuple[str, float]]:
    match = fts_query(query)
    if match is None:
        return []
    conds = [f"d.status IN ({', '.join('?' for _ in statuses)})"]
    params: list[Any] = [*statuses]
    if repo_id is not None:
        conds.append("d.repo_id = ?")
        params.append(repo_id)
    if branch is not None:
        conds.append("(d.branch = ? OR d.branch IS NULL)")
        params.append(branch)
    rows = db.query(
        f"""SELECT d.decision_id, {DECISION_BM25} AS score
            FROM decisions_fts JOIN decisions d ON d.decision_rowid = decisions_fts.rowid
            WHERE decisions_fts MATCH ? AND {" AND ".join(conds)}
            ORDER BY score ASC, d.valid_from DESC LIMIT ?""",
        [match, *params, limit],
    )
    return [(r[0], float(r[1])) for r in rows]
