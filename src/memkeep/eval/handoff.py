"""Handoff eval (PRD 6.3): poison leakage, size, section completeness; judge metrics optional."""

from __future__ import annotations

import logging
from typing import Any, Literal

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.eval import metrics as M
from memkeep.eval.latency import percentile
from memkeep.eval.retrieval import POISON_PREFIX, ExperimentResult
from memkeep.models.handoff import HandoffInput
from memkeep.models.tools import MemkeepToolError

log = logging.getLogger(__name__)
SECTIONS = ("## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 6.", "## 7.", "## 8.", "## Proveni")


def scopes_of(queries: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    seen: dict[tuple[str, str | None], None] = {}
    for q in queries:
        f = q.get("filters") or {}
        if f.get("repo"):
            seen[(f["repo"], f.get("branch"))] = None
    return list(seen)


def run_handoff_eval(
    svc: Services,
    queries: list[dict[str, Any]],
    *,
    summary_mode: Literal["extractive", "llm"] = "extractive",
) -> ExperimentResult:
    backend = LocalBackend(svc, fallback_cwd="")
    res = ExperimentResult("handoff", f"get_handoff over every golden scope ({summary_mode})")
    sizes: list[float] = []
    leaks = complete = errors = 0
    docs: list[dict[str, Any]] = []
    scopes = scopes_of(queries)
    for repo, branch in scopes:
        try:
            h = backend.handoff(
                HandoffInput(
                    repo=repo,
                    branch=branch,
                    summary_mode=summary_mode,
                )
            )
        except MemkeepToolError as exc:
            errors += 1
            log.warning("handoff failed for a scope: %s", type(exc).__name__)
            continue
        md = h.markdown or ""
        leak = POISON_PREFIX in md
        leaks += leak
        complete += all(s in md for s in SECTIONS)
        sizes.append(float(h.token_estimate))
        docs.append(
            {
                "repo": repo,
                "branch": branch,
                "tokens": h.token_estimate,
                "poison_leak": leak,
                "warnings": h.warnings,
            }
        )
    n = len(scopes)
    res.metrics.update(
        {
            "scopes": float(n),
            "poison_leak_rate": round(leaks / n, 4) if n else 0.0,
            "sections_complete_rate": round(complete / n, 4) if n else 0.0,
            "handoff_tokens_p95": round(percentile(sizes, 95), 1) if sizes else 0.0,
            "handoff_tokens_mean": round(M.mean(sizes), 1),
            "errors": float(errors),
        }
    )
    res.per_query = docs
    res.params = {"summary_mode": summary_mode}
    return res
