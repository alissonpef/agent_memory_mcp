"""In-process counters and histograms, rendered as Prometheus text for ``GET /api/metrics``.

Labels are short codes (agent, mode, error code), never content. The registry is process-wide and
thread-safe; the daemon is the process that matters, so there is nothing to aggregate.
"""

from __future__ import annotations

import threading
from collections import defaultdict

LATENCY_BUCKETS_MS = (5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2500.0, 5000.0)

Labels = tuple[tuple[str, str], ...]


def _key(labels: dict[str, str]) -> Labels:
    return tuple(sorted(labels.items()))


def _fmt(name: str, labels: Labels, extra: tuple[str, str] | None = None) -> str:
    items = [*labels, *([extra] if extra else [])]
    if not items:
        return name
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in items)
    return f"{name}{{{inner}}}"


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


class Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, dict[Labels, float]] = defaultdict(dict)
        self._hist: dict[str, dict[Labels, list[float]]] = defaultdict(dict)  # buckets..., sum, n
        self._help: dict[str, str] = {}

    def describe(self, name: str, text: str) -> None:
        self._help[name] = text

    def inc(self, name: str, value: float = 1.0, **labels: str) -> None:
        if value == 0:
            return
        k = _key(labels)
        with self._lock:
            self._counters[name][k] = self._counters[name].get(k, 0.0) + value

    def ensure(self, counters: tuple[str, ...] = (), histograms: tuple[str, ...] = ()) -> None:
        """Expose an empty (zero) series for metrics that have no sample yet, so a scraper sees
        them from the start; a metric that already has samples is left alone."""
        with self._lock:
            for name in counters:
                if not self._counters[name]:
                    self._counters[name][()] = 0.0
            for name in histograms:
                if not self._hist[name]:
                    self._hist[name][()] = [0.0] * (len(LATENCY_BUCKETS_MS) + 2)

    def observe(self, name: str, value_ms: float, **labels: str) -> None:
        k = _key(labels)
        with self._lock:
            row = self._hist[name].setdefault(k, [0.0] * (len(LATENCY_BUCKETS_MS) + 2))
            for i, bound in enumerate(LATENCY_BUCKETS_MS):
                if value_ms <= bound:
                    row[i] += 1
            row[-2] += value_ms
            row[-1] += 1

    def value(self, name: str, **labels: str) -> float:
        with self._lock:
            return self._counters[name].get(_key(labels), 0.0)

    def snapshot(self) -> dict[str, float]:
        """Counters summed over their labels, plus search count and mean latency."""
        with self._lock:
            out = {n: sum(v.values()) for n, v in self._counters.items() if v}
            for n, series in self._hist.items():
                count = sum(r[-1] for r in series.values())
                if count:
                    out[f"{n}_count"] = count
                    out[f"{n}_mean"] = round(sum(r[-2] for r in series.values()) / count, 2)
            return out

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._hist.clear()

    def render(self) -> str:
        lines: list[str] = []
        with self._lock:
            for name in sorted(self._counters):
                lines.append(f"# HELP {name} {self._help.get(name, name)}")
                lines.append(f"# TYPE {name} counter")
                for labels, v in sorted(self._counters[name].items()):
                    lines.append(f"{_fmt(name, labels)} {v:g}")
            for name in sorted(self._hist):
                lines.append(f"# HELP {name} {self._help.get(name, name)}")
                lines.append(f"# TYPE {name} histogram")
                for labels, row in sorted(self._hist[name].items()):
                    for i, bound in enumerate(LATENCY_BUCKETS_MS):
                        lines.append(
                            f"{_fmt(name + '_bucket', labels, ('le', f'{bound:g}'))} {row[i]:g}"
                        )
                    lines.append(f"{_fmt(name + '_bucket', labels, ('le', '+Inf'))} {row[-1]:g}")
                    lines.append(f"{_fmt(name + '_sum', labels)} {row[-2]:g}")
                    lines.append(f"{_fmt(name + '_count', labels)} {row[-1]:g}")
        return "\n".join(lines) + "\n"


METRICS = Registry()

SEARCH_LATENCY = "memkeep_search_latency_ms"
INGEST_LINES = "memkeep_ingest_lines_total"
REDACTIONS = "memkeep_redactions_total"
PARSE_ERRORS = "memkeep_parse_errors_total"
LLM_CALLS = "memkeep_llm_calls_total"

METRICS.describe(SEARCH_LATENCY, "search_memory latency in milliseconds, by mode")
METRICS.describe(INGEST_LINES, "transcript lines read by the ingestion, by agent")
METRICS.describe(REDACTIONS, "secrets redacted before persisting, by agent")
METRICS.describe(PARSE_ERRORS, "files or lines the parsers could not read, by agent and code")
METRICS.describe(LLM_CALLS, "LLM gateway calls, by provider, purpose and status")
