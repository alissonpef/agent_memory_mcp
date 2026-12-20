"""Persistence and aggregation queries for per-call agent token usage."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from memkeep.store.db import Database
from memkeep.timeutil import parse_ts, utcnow

Granularity = Literal["hour", "day", "week", "month"]
VALID_GRANULARITIES: tuple[Granularity, ...] = ("hour", "day", "week", "month")

TOKEN_USAGE_COLUMNS = (
    "usage_id",
    "session_id",
    "agent",
    "model",
    "ts",
    "is_sidechain",
    "input_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "output_tokens",
    "reasoning_tokens",
    "source_file_id",
    "source_line",
    "source_offset",
)

UPSERT_USAGE_SQL = """
INSERT INTO token_usage(
  usage_id, session_id, agent, model, ts, is_sidechain,
  input_tokens, cache_read_tokens, cache_write_tokens,
  output_tokens, reasoning_tokens,
  source_file_id, source_line, source_offset
)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(usage_id) DO UPDATE SET
  model = COALESCE(excluded.model, token_usage.model),
  ts = CASE WHEN excluded.ts > token_usage.ts THEN excluded.ts ELSE token_usage.ts END,
  is_sidechain = MAX(token_usage.is_sidechain, excluded.is_sidechain),
  input_tokens = MAX(token_usage.input_tokens, excluded.input_tokens),
  cache_read_tokens = MAX(token_usage.cache_read_tokens, excluded.cache_read_tokens),
  cache_write_tokens = MAX(token_usage.cache_write_tokens, excluded.cache_write_tokens),
  output_tokens = MAX(token_usage.output_tokens, excluded.output_tokens),
  reasoning_tokens = MAX(token_usage.reasoning_tokens, excluded.reasoning_tokens),
  source_file_id = excluded.source_file_id,
  source_line = excluded.source_line,
  source_offset = excluded.source_offset
"""

_DEFAULT_WINDOW_DAYS: dict[Granularity, int] = {
    "hour": 2,
    "day": 30,
    "week": 90,
    "month": 365,
}


@dataclass(frozen=True)
class UsageQuery:
    granularity: Granularity = "day"
    repo_id: str | None = None
    agent: str | None = None
    model: str | None = None
    include_sidechains: bool = True
    since: str | None = None
    until: str | None = None


@dataclass
class TokenBucket:
    calls: int = 0
    input_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
            + self.output_tokens
        )

    def add(self, row: Any) -> None:
        self.calls += 1
        self.input_tokens += int(row["input_tokens"] or 0)
        self.cache_read_tokens += int(row["cache_read_tokens"] or 0)
        self.cache_write_tokens += int(row["cache_write_tokens"] or 0)
        self.output_tokens += int(row["output_tokens"] or 0)
        self.reasoning_tokens += int(row["reasoning_tokens"] or 0)

    def as_dict(self, **extra: Any) -> dict[str, Any]:
        return {
            **extra,
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "cache_write_tokens": self.cache_write_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
        }


@dataclass
class _Aggregators:
    totals: TokenBucket = field(default_factory=TokenBucket)
    series: dict[str, TokenBucket] = field(default_factory=lambda: defaultdict(TokenBucket))
    by_repo: dict[tuple[str, str], TokenBucket] = field(
        default_factory=lambda: defaultdict(TokenBucket)
    )
    by_agent: dict[str, TokenBucket] = field(default_factory=lambda: defaultdict(TokenBucket))
    by_model: dict[tuple[str, str], TokenBucket] = field(
        default_factory=lambda: defaultdict(TokenBucket)
    )


def upsert_token_usage(db: Database, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        return
    db.executemany(
        UPSERT_USAGE_SQL,
        [tuple(r.get(c) for c in TOKEN_USAGE_COLUMNS) for r in rows],
    )


def delete_token_usage_from_file(db: Database, file_id: int) -> None:
    db.execute("DELETE FROM token_usage WHERE source_file_id = ?", (file_id,))


def _bucket_label(dt_utc: datetime, granularity: Granularity) -> str:
    local = dt_utc.astimezone()
    if granularity == "hour":
        return local.strftime("%Y-%m-%d %H:00")
    if granularity == "day":
        return local.strftime("%Y-%m-%d")
    if granularity == "week":
        monday = local - timedelta(days=local.weekday())
        iso_year, iso_week, _ = local.isocalendar()
        return f"{iso_year}-W{iso_week:02d} ({monday.strftime('%m-%d')})"
    return local.strftime("%Y-%m")


def _where_clause(q: UsageQuery) -> tuple[str, list[Any]]:
    clauses: list[str] = ["s.tombstoned = 0"]
    params: list[Any] = []
    if q.repo_id == "__unassigned__":
        clauses.append("s.repo_id IS NULL")
    elif q.repo_id:
        clauses.append("s.repo_id = ?")
        params.append(q.repo_id)
    if q.agent:
        clauses.append("u.agent = ?")
        params.append(q.agent)
    if q.model == "unknown":
        clauses.append("u.model IS NULL")
    elif q.model:
        clauses.append("u.model = ?")
        params.append(q.model)
    if not q.include_sidechains:
        clauses.append("u.is_sidechain = 0 AND s.is_sidechain = 0")
    if q.since:
        clauses.append("u.ts >= ?")
        params.append(q.since)
    else:
        default_since = utcnow() - timedelta(days=_DEFAULT_WINDOW_DAYS[q.granularity])
        clauses.append("u.ts >= ?")
        params.append(default_since.isoformat().replace("+00:00", "Z"))
    if q.until:
        clauses.append("u.ts <= ?")
        params.append(q.until)
    return " AND ".join(clauses), params


def _available_models(db: Database) -> list[dict[str, str]]:
    rows = db.query(
        """SELECT DISTINCT u.agent, COALESCE(u.model, 'unknown') AS model
           FROM token_usage u
           JOIN sessions s ON s.session_id = u.session_id
           WHERE s.tombstoned = 0
           ORDER BY u.agent, model"""
    )
    return [{"agent": str(r["agent"]), "model": str(r["model"])} for r in rows]


def _sorted_rows(
    mapping: dict[tuple[str, str], TokenBucket], key_a: str, key_b: str
) -> list[dict[str, Any]]:
    items = sorted(mapping.items(), key=lambda kv: (-kv[1].total_tokens, kv[0][0], kv[0][1]))
    return [b.as_dict(**{key_a: k[0], key_b: k[1]}) for k, b in items]


def query_usage_report(db: Database, q: UsageQuery) -> dict[str, Any]:
    """Aggregate token usage across repositories, agents, models, and local-time buckets."""
    where, params = _where_clause(q)
    rows = db.query(
        f"""SELECT u.ts, u.agent, COALESCE(u.model, 'unknown') AS model,
                   COALESCE(s.repo_id, '__unassigned__') AS repo_id,
                   COALESCE(r.name, 'Unassigned') AS repo_name,
                   u.input_tokens, u.cache_read_tokens, u.cache_write_tokens,
                   u.output_tokens, u.reasoning_tokens
            FROM token_usage u
            JOIN sessions s ON s.session_id = u.session_id
            LEFT JOIN repos r ON r.repo_id = s.repo_id
            WHERE {where}
            ORDER BY u.ts""",  # noqa: S608  # static clauses; all values are bound params
        params,
    )
    agg = _Aggregators()
    for row in rows:
        ts = parse_ts(row["ts"])
        if ts is None:
            continue
        agg.totals.add(row)
        agg.series[_bucket_label(ts, q.granularity)].add(row)
        agg.by_repo[(str(row["repo_id"]), str(row["repo_name"]))].add(row)
        agg.by_agent[str(row["agent"])].add(row)
        agg.by_model[(str(row["agent"]), str(row["model"]))].add(row)

    series = [b.as_dict(bucket=k) for k, b in sorted(agg.series.items(), reverse=True)]
    by_agent = [
        b.as_dict(agent=k)
        for k, b in sorted(agg.by_agent.items(), key=lambda kv: (-kv[1].total_tokens, kv[0]))
    ]
    return {
        "granularity": q.granularity,
        "window_days": _DEFAULT_WINDOW_DAYS[q.granularity] if not q.since else None,
        "totals": agg.totals.as_dict(),
        "series": series,
        "by_repo": _sorted_rows(agg.by_repo, "repo_id", "repo_name"),
        "by_agent": by_agent,
        "by_model": _sorted_rows(agg.by_model, "agent", "model"),
        "models": _available_models(db),
        "has_any_data": bool(db.scalar("SELECT 1 FROM token_usage LIMIT 1")),
    }
