"""``memkeep eval all|compare``: profiles, gates and MLflow logging (PRD 6.4, 6.5)."""

from __future__ import annotations

import json
import logging
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from memkeep.config import Settings
from memkeep.eval import decisions as D
from memkeep.eval.corpus import EvalCorpus, build_corpus
from memkeep.eval.experiments import experiment_names, run_retrieval
from memkeep.eval.guard import assert_cloud_allowed
from memkeep.eval.handoff import run_handoff_eval
from memkeep.eval.judge import Judge
from memkeep.eval.redaction import run_redaction
from memkeep.eval.retrieval import ExperimentResult
from memkeep.eval.tracking import Tracker, common_params
from memkeep.llm.gateway import LlmGateway

log = logging.getLogger(__name__)

SUITES = ("retrieval", "redaction", "decisions", "handoff", "latency")
BASELINE = Path("eval/baselines/ci_baseline.json")
GATE_DROP_PP = 0.02


@dataclass
class EvalReport:
    results: dict[str, list[ExperimentResult]] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    def get(self, suite: str, name: str) -> ExperimentResult | None:
        return next((r for r in self.results.get(suite, []) if r.name == name), None)

    def details(self) -> dict[str, Any]:
        """Per-experiment parameters and diagnostics (discard reasons, statuses, violations)."""
        return {
            suite: {r.name: r.params for r in results} for suite, results in self.results.items()
        }

    def summary(self) -> dict[str, Any]:
        return {
            suite: {r.name: ({"skipped": r.skipped} if r.skipped else r.metrics) for r in results}
            for suite, results in self.results.items()
        }


def ci_baseline_payload(report: EvalReport) -> dict[str, Any]:
    out: dict[str, Any] = {"retrieval": {}}
    for r in report.results.get("retrieval", []):
        if not r.skipped:
            out["retrieval"][r.name] = {
                k: r.metrics[k]
                for k in ("recall_at_10", "mrr_at_10", "current_vs_old_acc")
                if k in r.metrics
            }
    return out


def check_gates(report: EvalReport, baseline: dict[str, Any] | None) -> list[str]:
    """CI gates of PRD 6.5. Each message starts with ``regression:`` or ``gate:``."""
    bad: list[str] = []
    get = report.get
    b1 = get("retrieval", "B1")
    if b1 and not b1.skipped and b1.metrics.get("recall_at_10", 0) < 0.70:
        bad.append(f"gate: recall_at_10(B1)={b1.metrics.get('recall_at_10')} < 0.70")
    for name in ("B0", "B1", "H1"):
        r = get("retrieval", name)
        if r and not r.skipped and r.metrics.get("poison_leak_rate", 0) > 0:
            bad.append(f"gate: poison_leak_rate({name})={r.metrics['poison_leak_rate']} > 0")
        if r and not r.skipped and r.metrics.get("poison_probe_leak_rate", 0) > 0:
            bad.append(
                f"gate: poison_probe_leak_rate({name})={r.metrics['poison_probe_leak_rate']} > 0"
            )
    h1 = get("retrieval", "H1")
    if h1 and not h1.skipped and h1.metrics.get("current_vs_old_acc", 1) < 0.90:
        bad.append(f"gate: current_vs_old_acc(H1)={h1.metrics.get('current_vs_old_acc')} < 0.90")
    if baseline:
        for name, base in baseline.get("retrieval", {}).items():
            r = get("retrieval", name)
            if r and not r.skipped and "recall_at_10" in base:
                drop = base["recall_at_10"] - r.metrics.get("recall_at_10", 0.0)
                if drop > GATE_DROP_PP:
                    bad.append(
                        f"regression: recall_at_10({name}) {r.metrics.get('recall_at_10')} vs "
                        f"baseline {base['recall_at_10']} (drop {drop * 100:.1f} p.p. > 2)"
                    )
    red = get("redaction", "redaction")
    if red:
        if red.metrics.get("redaction_recall", 0) < 1.0:
            bad.append(f"gate: redaction_recall={red.metrics.get('redaction_recall')} < 1.00")
        if red.metrics.get("redaction_fp_rate", 0) > 0.02:
            bad.append(f"gate: redaction_fp_rate={red.metrics.get('redaction_fp_rate')} > 0.02")
    dec = get("decisions", "L0-fake")
    if dec and dec.metrics.get("invariant_violations", 0) > 0:
        bad.append(f"gate: decisions invariant violations: {dec.params.get('violations')}")
    if b1 and not b1.skipped and b1.metrics.get("latency_p95_ms", 0) > 500:
        bad.append(f"gate: latency p95 (lexical) {b1.metrics.get('latency_p95_ms')} ms > 500")
    return bad


def _embed_fn(corpus: EvalCorpus) -> Callable[[list[str]], list[list[float]]]:
    return corpus.services.embedder.embed_documents


def run_eval(
    *,
    dataset: Path,
    profile: str,
    tracker: Tracker,
    settings: Settings,
    suites: tuple[str, ...] = SUITES,
    scratch: Path | None = None,
    embedder: str | None = None,
    llm_provider: str | None = None,
    ollama_model: str | None = None,
    max_sessions: int | None = None,
    distractors: Path | None = None,
    judge: Judge | None = None,
    baseline: dict[str, Any] | None = None,
    log_fn: Callable[[str], None] = lambda _m: None,
) -> EvalReport:
    """Run the suites of ``profile``. ``smoke`` is offline and model-free (CI); ``full`` uses the
    configured embedder and rerankers and, with Ollama, the real consolidation (L1)."""
    smoke = profile == "smoke"
    provider = embedder or ("fake" if smoke else settings.embedding.provider)
    llm = llm_provider or ("fake" if smoke else settings.llm.provider)
    assert_cloud_allowed(llm, dataset)  # before anything is built or called
    scratch = scratch or Path(tempfile.gettempdir()) / "memkeep-eval"
    report = EvalReport()
    qs = [
        json.loads(x)
        for x in (dataset / "golden_queries.jsonl").read_text("utf-8").splitlines()
        if x.strip()
    ]
    base_params = common_params(settings, dataset)
    tags = {"profile": profile, "dataset": "synthetic-only"}

    corpus: EvalCorpus | None = None
    if {"retrieval", "handoff", "latency"} & set(suites):
        log_fn(f"building the retrieval corpus (embedder={provider})")
        model = None if provider == "fake" else settings.embedding.model
        corpus = build_corpus(
            dataset, scratch / "retrieval", provider=provider, model=model, distractors=distractors
        )
    try:
        # latency is measured by the retrieval runs, so "--suites latency" alone runs them too
        if {"retrieval", "latency"} & set(suites) and corpus:
            names = experiment_names(profile)

            def bge() -> EvalCorpus:
                log_fn("building the bge-m3 corpus (B2b, H2)")
                return build_corpus(
                    dataset,
                    scratch / "bge",
                    provider="sentence_transformers",
                    model="BAAI/bge-m3",
                )

            results = run_retrieval(corpus, qs, names, bge_corpus=bge, fake_rerank=smoke)
            emb_name = f"{corpus.embedder_provider}:{corpus.embedder_model}"
            if "retrieval" in suites:
                report.results["retrieval"] = results
                for r in results:
                    log_fn(f"  {r.name}: {r.skipped or r.metrics}")
                    tracker.log("memkeep-retrieval", r, {**base_params, "embedder": emb_name}, tags)
            lat = _latency_results(results)
            report.results["latency"] = lat
            if "latency" in suites:
                for r in lat:
                    tracker.log("memkeep-latency", r, base_params, tags)
        if "handoff" in suites and corpus:
            h = run_handoff_eval(corpus.services, qs)
            report.results["handoff"] = [h]
            tracker.log("memkeep-handoff", h, base_params, tags)
            if judge is not None or (not smoke and llm == "ollama"):
                from memkeep.eval.judge import ollama_judge, run_judge

                s = corpus.services
                s.settings.llm.provider = "ollama"
                if ollama_model:
                    s.settings.llm.ollama_model = ollama_model
                s._gateway = None  # rebuilt with the settings above
                the_judge = judge or ollama_judge(
                    s.settings.llm.ollama_model, s.settings.llm.ollama_base_url
                )
                j = run_judge(s, qs, the_judge)
                report.results["handoff"].append(j)
                log_fn(f"  handoff-judge: {j.metrics}")
                tracker.log("memkeep-handoff", j, {**base_params, "llm_provider": "ollama"}, tags)
        if "redaction" in suites:
            from memkeep.eval.corpus import materialize_copy

            ds = materialize_copy(dataset, scratch / "redaction")
            red = run_redaction(ds)
            report.results["redaction"] = [red]
            tracker.log("memkeep-redaction", red, base_params, tags)
        if "decisions" in suites:
            report.results["decisions"] = _decisions(
                dataset, scratch, smoke, llm, ollama_model, settings, max_sessions, log_fn, provider
            )
            for r in report.results["decisions"]:
                tracker.log("memkeep-decisions", r, {**base_params, "llm_provider": llm}, tags)
    finally:
        if corpus:
            corpus.close()
    report.failures = check_gates(report, baseline) if smoke else []
    return report


def _latency_results(results: list[ExperimentResult]) -> list[ExperimentResult]:
    names = {"B1": "lexical", "B2": "semantic", "H1": "hybrid", "H3": "hybrid+rerank"}
    out = []
    for r in results:
        if r.name in names and not r.skipped:
            lr = ExperimentResult(
                f"latency-{names[r.name]}",
                f"search latency, mode {names[r.name]}",
                params={"experiment": r.name},
            )
            lr.metrics = {k: v for k, v in r.metrics.items() if k.startswith("latency_")}
            out.append(lr)
    return out


def _decisions(
    dataset: Path,
    scratch: Path,
    smoke: bool,
    llm: str,
    ollama_model: str | None,
    settings: Settings,
    max_sessions: int | None,
    log_fn: Callable[[str], None],
    provider: str,
) -> list[ExperimentResult]:
    model = None if provider == "fake" else settings.embedding.model
    out: list[ExperimentResult] = []
    jobs: list[tuple[str, str, str]] = []  # (id, description, kind)
    if smoke or llm == "fake":
        jobs.append(("L0-fake", "consolidation graph with a perfect scripted model", "oracle"))
    jobs.append(("L3", "heuristics only (no LLM)", "heuristic"))
    if not smoke and llm == "ollama":
        used = ollama_model or settings.llm.ollama_model
        jobs.append((f"L1[{used}]", f"consolidation with Ollama {used}", "llm"))
    if not smoke and llm == "gemini":
        jobs.append(("L2", f"consolidation with Gemini {settings.llm.gemini_model}", "llm"))
    for name, desc, kind in jobs:
        corpus = build_corpus(
            dataset,
            scratch / ("dec-" + re.sub(r"[^A-Za-z0-9._-]", "_", name)),
            provider=provider,
            model=model,
            seed_decisions=False,
        )
        try:
            golden = corpus.dataset.golden_decisions()
            sessions = D.golden_sessions(corpus.services, golden)
            if max_sessions:
                sessions = sessions[:max_sessions]
            embed = None if provider == "fake" else _embed_fn(corpus)
            repo_of = {
                r["name"]: r["repo_id"]
                for r in corpus.services.db.query("SELECT repo_id, name FROM repos")
            }
            if kind == "heuristic":
                from memkeep.eval.retrieval import ExperimentResult as ER

                preds = D.heuristic_only(corpus.services, sessions)
                res = ER(name, desc)
                pp = [
                    D.Predicted(f"H{i}", p["repo_id"], p["statement"], p["evidence"], set())
                    for i, p in enumerate(preds)
                ]
                ev_scope = {
                    r[0]
                    for sid in sessions
                    for r in corpus.services.db.query(
                        "SELECT message_id FROM messages WHERE session_id = ?", (sid,)
                    )
                }
                scope = [g for g in golden if set(g["evidence_message_ids"]) & ev_scope]
                res.metrics = D.score(pp, golden, repo_of, embed, scope_golden=scope)
                res.metrics["llm_calls_per_session"] = 0.0
                res.metrics["sessions"] = float(len(sessions))
                out.append(res)
            else:
                svc = corpus.services
                if kind == "oracle":
                    svc.settings.llm.provider = "fake"
                    ev_ids = sorted({m for g in golden for m in g["evidence_message_ids"]})
                    texts = {
                        r[0]: r[1] or ""
                        for r in svc.db.query(
                            "SELECT message_id, text FROM messages WHERE message_id IN "
                            f"({', '.join('?' for _ in ev_ids)})",
                            ev_ids,
                        )
                    }
                    chat = D.oracle_chat(golden, texts)
                    gateway = LlmGateway(svc.settings, svc.db, clients={"fake": chat})
                else:
                    svc.settings.llm.provider = llm  # type: ignore[assignment]
                    if ollama_model:
                        svc.settings.llm.ollama_model = ollama_model
                    gateway = LlmGateway(svc.settings, svc.db)
                    if llm == "gemini":
                        # only the synthetic dataset gets here (assert_cloud_allowed), and the
                        # synthetic repos must opt in explicitly for the policy to allow it
                        svc.db.execute("UPDATE repos SET is_confidential = 0, allow_cloud_llm = 1")
                log_fn(f"{name}: consolidating {len(sessions)} sessions")
                res = D.run_decisions(
                    name,
                    desc,
                    svc,
                    gateway,
                    golden,
                    sessions=sessions,
                    embed=embed,
                    params={"prompt_version": _prompt_version(), "llm_model": ollama_model or ""},
                    progress=partial(_progress, log_fn, name),
                )
                out.append(res)
            log_fn(f"  {name}: {out[-1].metrics}")
        finally:
            corpus.close()
    return out


def _progress(log_fn: Callable[[str], None], name: str, i: int, n: int) -> None:
    if i % 10 == 0:
        log_fn(f"  {name}: {i}/{n}")


def _prompt_version() -> str:
    from memkeep.consolidate.prompts import PROMPT_VERSION

    return PROMPT_VERSION
