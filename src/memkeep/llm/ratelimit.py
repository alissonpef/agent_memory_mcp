"""Persistent rate limiter for cloud LLM calls (PRD 5.12; table ``ratelimit_state``).

Fixed windows aligned to UTC: one minute for requests (``rpm``) and tokens (``tpm``), one UTC day
for requests (``rpd``). Counts survive restarts, so a daemon restart cannot spend the daily slice
twice. A call is admitted only if every bucket has room; admission and the increment happen in
one transaction (D-032).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from memkeep.store.db import Database
from memkeep.timeutil import to_iso


class RateLimitedError(RuntimeError):
    """The local budget (or the provider, with HTTP 429) refused the call."""

    def __init__(self, scope: str, retry_after_s: float) -> None:
        super().__init__(f"rate limited ({scope}); retry after {retry_after_s:.0f}s")
        self.scope = scope
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class Limits:
    rpm: int
    rpd: int
    tpm: int


def _minute(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0)


def _day(now: datetime) -> datetime:
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class RateLimiter:
    def __init__(
        self,
        db: Database,
        key: str,
        limits: Limits,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.db = db
        self.key = key  # e.g. "gemini:gemini-3.5-flash-lite"
        self.limits = limits
        self.clock = clock

    def _buckets(self, now: datetime, tokens: int) -> list[tuple[str, datetime, int, int, float]]:
        """(bucket, window_start, cost, limit, seconds until the window ends)."""
        m, d = _minute(now), _day(now)
        until_m = (m + timedelta(minutes=1) - now).total_seconds()
        until_d = (d + timedelta(days=1) - now).total_seconds()
        return [
            (f"{self.key}:rpm", m, 1, self.limits.rpm, until_m),
            (f"{self.key}:tpm", m, tokens, self.limits.tpm, until_m),
            (f"{self.key}:rpd", d, 1, self.limits.rpd, until_d),
        ]

    def _used(self, bucket: str, window: datetime) -> int:
        row = self.db.query_one(
            "SELECT window_start, used FROM ratelimit_state WHERE bucket = ?", (bucket,)
        )
        if row is None or row["window_start"] != to_iso(window):
            return 0
        return int(row["used"])

    def acquire(self, tokens: int = 0) -> None:
        """Reserve one request and ``tokens`` tokens, or raise ``RateLimitedError``."""
        now = self.clock()
        buckets = self._buckets(now, max(0, tokens))
        with self.db.tx():
            # the daily bucket is reported first: it decides whether to wait or stop for today
            for name, window, cost, limit, until in sorted(buckets, key=lambda b: -b[4]):
                if self._used(name, window) + cost > limit:
                    raise RateLimitedError(name.rsplit(":", 1)[-1], math.ceil(until))
            for name, window, cost, _, _ in buckets:
                self.db.execute(
                    """INSERT INTO ratelimit_state(bucket, window_start, used) VALUES (?,?,?)
                       ON CONFLICT(bucket) DO UPDATE SET
                         used = CASE WHEN window_start = excluded.window_start
                                     THEN used + excluded.used ELSE excluded.used END,
                         window_start = excluded.window_start""",
                    (name, to_iso(window), cost),
                )

    def usage(self) -> dict[str, int]:
        now = self.clock()
        return {
            name.rsplit(":", 1)[-1]: self._used(name, window)
            for name, window, _, _, _ in self._buckets(now, 0)
        }
