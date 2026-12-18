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
from memkeep.consolidate.prompts import PROMPT_VERSION
from memkeep.eval import decisions as D
from memkeep.eval.corpus import CorpusOptions, EvalCorpus, build_corpus, materialize_copy
from memkeep.eval.experiments import experiment_names, run_retrieval
from memkeep.eval.guard import assert_cloud_allowed
from memkeep.eval.handoff import run_handoff_eval
from memkeep.eval.judge import Judge, ollama_judge, run_judge
from memkeep.eval.redaction import run_redaction
from memkeep.eval.retrieval import ExperimentResult
from memkeep.eval.tracking import Tracker, common_params
from memkeep.llm.gateway import LlmGateway

log = logging.getLogger(__name__)

SUITES = ("retrieval", "redaction", "decisions", "handoff", "latency")
BASELINE = Path("configs/baselines/ci_baseline.json")
GATE_DROP_PP = 0.02
MIN_B1_RECALL_AT_10 = 0.70
MIN_H1_CURRENT_VS_OLD = 0.90
MAX_REDACTION_FP_RATE = 0.02
MAX_LEXICAL_P95_MS = 500
PROGRESS_STEP = 10


@dataclass(frozen=True)
class EvalRunOptions:
    """Optional knobs for ``run_eval``."""

    suites: tuple[str, ...] = SUITES
    scratch: Path | None = None
    embedder: str | None = None
    llm_provider: str | None = None
    ollama_model: str | None = None
    max_sessions: int | None = None
    distractors: Path | None = None
    judge: Judge | None = None
    baseline: dict[str, Any] | None = None
    log_fn: Callable[[str], None] = lambda _m: None


@dataclass
class EvalReport:
    results: dict[str, list[ExperimentResult]] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    def get(self, suite: str, name: str) -> ExperimentResult | None:
        return next((r for r in self.results.get(suite, []) if r.name == name), None)

    def details(self) -> dict[str, Any]:
        """Per-experiment parameters and diagnostics."""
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


def _check_retrieval_gates(report: EvalReport, baseline: dict[str, Any] | None) -> list[str]:
    bad: list[str] = []
    b1 = report.get("retrieval", "B1")
    if b1 and not b1.skipped and b1.metrics.get("recall_at_10", 0) < MIN_B1_RECALL_AT_10:
        bad.append(f"gate: recall_at_10(B1)={b1.metrics.get('recall_at_10')} < 0.70")
    if b1 and not b1.skipped and b1.metrics.get("latency_p95_ms", 0) > MAX_LEXICAL_P95_MS:
        bad.append(f"gate: latency p95 (lexical) {b1.metrics.get('latency_p95_ms')} ms > 500")
    for name in ("B0", "B1", "H1"):
        r = report.get("retrieval", name)
        if r and not r.skipped and r.metrics.get("poison_leak_rate", 0) > 0:
            bad.append(f"gate: poison_leak_rate({name})={r.metrics['poison_leak_rate']} > 0")
        if r and not r.skipped and r.metrics.get("poison_probe_leak_rate", 0) > 0:
            bad.append(
                f"gate: poison_probe_leak_rate({name})={r.metrics['poison_probe_leak_rate']} > 0"
            )
    h1 = report.get("retrieval", "H1")
    if h1 and not h1.skipped and h1.metrics.get("current_vs_old_acc", 1) < MIN_H1_CURRENT_VS_OLD:
        bad.append(f"gate: current_vs_old_acc(H1)={h1.metrics.get('current_vs_old_acc')} < 0.90")
    for name, base in (baseline or {}).get("retrieval", {}).items():
        r = report.get("retrieval", name)
        if r and not r.skipped and "recall_at_10" in base:
            drop = base["recall_at_10"] - r.metrics.get("recall_at_10", 0.0)
            if drop > GATE_DROP_PP:
                bad.append(
                    f"regression: recall_at_10({name}) {r.metrics.get('recall_at_10')} vs "
                    f"baseline {base['recall_at_10']} (drop {drop * 100:.1f} p.p. > 2)"
                )
    return bad


def check_gates(report: EvalReport, baseline: dict[str, Any] | None) -> list[str]:
    """CI gates of PRD 6.5. Each message starts with ``regression:`` or ``gate:``."""
    bad = _check_retrieval_gates(report, baseline)
    red = report.get("redaction", "redaction")
    if red:
        if red.metrics.get("redaction_recall", 0) < 1.0:
            bad.append(f"gate: redaction_recall={red.metrics.get('redaction_recall')} < 1.00")
        if red.metrics.get("redaction_fp_rate", 0) > MAX_REDACTION_FP_RATE:
            bad.append(f"gate: redaction_fp_rate={red.metrics.get('redaction_fp_rate')} > 0.02")
    dec = report.get("decisions", "L0-fake")
    if dec and dec.metrics.get("invariant_violations", 0) > 0:
        bad.append(f"gate: decisions invariant violations: {dec.params.get('violations')}")
    return bad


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


def _run_retrieval_and_latency(
    corpus: EvalCorpus,
    qs: list[dict[str, Any]],
    ctx: tuple[str, Path, Path, EvalRunOptions, Tracker, dict[str, str], dict[str, str]],
    report: EvalReport,
) -> None:
    profile, dataset, scratch, opts, tracker, base_params, tags = ctx
    smoke = profile == "smoke"

    def bge() -> EvalCorpus:
        opts.log_fn("building the bge-m3 corpus (B2b, H2)")
        return build_corpus(
            dataset,
            scratch / "bge",
            CorpusOptions(provider="sentence_transformers", model="BAAI/bge-m3"),
        )

    results = run_retrieval(
        corpus, qs, experiment_names(profile), bge_corpus=bge, fake_rerank=smoke
    )
    emb_name = f"{corpus.embedder_provider}:{corpus.embedder_model}"
    if "retrieval" in opts.suites:
        report.results["retrieval"] = results
        for r in results:
            opts.log_fn(f"  {r.name}: {r.skipped or r.metrics}")
            tracker.log("memkeep-retrieval", r, {**base_params, "embedder": emb_name}, tags)
    lat = _latency_results(results)
    report.results["latency"] = lat
    if "latency" in opts.suites:
        for r in lat:
            tracker.log("memkeep-latency", r, base_params, tags)


def _run_handoff_suite(
    corpus: EvalCorpus,
    qs: list[dict[str, Any]],
    ctx: tuple[str, str, EvalRunOptions, Tracker],
    meta: tuple[dict[str, str], dict[str, str]],
) -> list[ExperimentResult]:
    profile, llm, opts, tracker = ctx
    base_params, tags = meta
    smoke = profile == "smoke"
    out = [run_handoff_eval(corpus.services, qs)]
    tracker.log("memkeep-handoff", out[0], base_params, tags)
    if opts.judge is not None or (not smoke and llm == "ollama"):
        s = corpus.services
        s.settings.llm.provider = "ollama"
        if opts.ollama_model:
            s.settings.llm.ollama_model = opts.ollama_model
        s._gateway = None
        the_judge = opts.judge or ollama_judge(
            s.settings.llm.ollama_model, s.settings.llm.ollama_base_url
        )
        j = run_judge(s, qs, the_judge)
        out.append(j)
        opts.log_fn(f"  handoff-judge: {j.metrics}")
        tracker.log("memkeep-handoff", j, {**base_params, "llm_provider": "ollama"}, tags)
    return out


def _maybe_build_corpus(
    dataset: Path,
    scratch: Path,
    provider: str,
    settings: Settings,
    opts: EvalRunOptions,
) -> EvalCorpus | None:
    if not ({"retrieval", "handoff", "latency"} & set(opts.suites)):
        return None
    opts.log_fn(f"building the retrieval corpus (embedder={provider})")
    model = None if provider == "fake" else settings.embedding.model
    return build_corpus(
        dataset,
        scratch / "retrieval",
        CorpusOptions(provider=provider, model=model, distractors=opts.distractors),
    )


def run_eval(
    *,
    dataset: Path,
    profile: str,
    tracker: Tracker,
    settings: Settings,
    options: EvalRunOptions | None = None,
) -> EvalReport:
    """Run the suites of ``profile`` over ``dataset``."""
    opts = options or EvalRunOptions()
    smoke = profile == "smoke"
    provider = opts.embedder or ("fake" if smoke else settings.embedding.provider)
    llm = opts.llm_provider or ("fake" if smoke else settings.llm.provider)
    assert_cloud_allowed(llm, dataset)
    scratch = opts.scratch or Path(tempfile.gettempdir()) / "memkeep-eval"
    report = EvalReport()
    qs = [
        json.loads(x)
        for x in (dataset / "golden_queries.jsonl").read_text("utf-8").splitlines()
        if x.strip()
    ]
    base_params = common_params(settings, dataset)
    tags = {"profile": profile, "dataset": "synthetic-only"}
    corpus = _maybe_build_corpus(dataset, scratch, provider, settings, opts)
    try:
        if {"retrieval", "latency"} & set(opts.suites) and corpus:
            _run_retrieval_and_latency(
                corpus, qs, (profile, dataset, scratch, opts, tracker, base_params, tags), report
            )
        if "handoff" in opts.suites and corpus:
            report.results["handoff"] = _run_handoff_suite(
                corpus, qs, (profile, llm, opts, tracker), (base_params, tags)
            )
        if "redaction" in opts.suites:
            red = run_redaction(materialize_copy(dataset, scratch / "redaction"))
            report.results["redaction"] = [red]
            tracker.log("memkeep-redaction", red, base_params, tags)
        if "decisions" in opts.suites:
            report.results["decisions"] = _decisions(
                dataset, scratch, (smoke, llm, provider), settings, opts
            )
            for r in report.results["decisions"]:
                tracker.log("memkeep-decisions", r, {**base_params, "llm_provider": llm}, tags)
    finally:
        if corpus:
            corpus.close()
    report.failures = check_gates(report, opts.baseline) if smoke else []
    return report


def _run_heuristic_decisions(
    corpus: EvalCorpus, name: str, desc: str, sessions: list[str], embed: Any
) -> ExperimentResult:
    golden = corpus.dataset.golden_decisions()
    repo_of = {
        r["name"]: r["repo_id"] for r in corpus.services.db.query("SELECT repo_id, name FROM repos")
    }
    preds = D.heuristic_only(corpus.services, sessions)
    res = ExperimentResult(name, desc)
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
    return res


def _decision_gateway(
    corpus: EvalCorpus, kind: str, llm: str, ollama_model: str | None
) -> LlmGateway:
    svc = corpus.services
    golden = corpus.dataset.golden_decisions()
    if kind == "oracle":
        svc.settings.llm.provider = "fake"
        ev_ids = sorted({m for g in golden for m in g["evidence_message_ids"]})
        texts = {
            r[0]: r[1] or ""
            for r in svc.db.query(
                "SELECT message_id, text FROM messages "
                "WHERE message_id IN (SELECT value FROM json_each(?))",
                (json.dumps(ev_ids),),
            )
        }
        return LlmGateway(svc.settings, svc.db, clients={"fake": D.oracle_chat(golden, texts)})
    svc.settings.llm.provider = llm  # type: ignore[assignment]
    if ollama_model:
        svc.settings.llm.ollama_model = ollama_model
    if llm == "gemini":
        svc.db.execute("UPDATE repos SET is_confidential = 0, allow_cloud_llm = 1")
    return LlmGateway(svc.settings, svc.db)


def _decisions(
    dataset: Path,
    scratch: Path,
    modes: tuple[bool, str, str],
    settings: Settings,
    opts: EvalRunOptions,
) -> list[ExperimentResult]:
    smoke, llm, provider = modes
    model = None if provider == "fake" else settings.embedding.model
    out: list[ExperimentResult] = []
    jobs: list[tuple[str, str, str]] = []
    if smoke or llm == "fake":
        jobs.append(("L0-fake", "consolidation graph with a perfect scripted model", "oracle"))
    jobs.append(("L3", "heuristics only (no LLM)", "heuristic"))
    if not smoke and llm == "ollama":
        used = opts.ollama_model or settings.llm.ollama_model
        jobs.append((f"L1[{used}]", f"consolidation with Ollama {used}", "llm"))
    if not smoke and llm == "gemini":
        jobs.append(("L2", f"consolidation with Gemini {settings.llm.gemini_model}", "llm"))
    for name, desc, kind in jobs:
        corpus = build_corpus(
            dataset,
            scratch / ("dec-" + re.sub(r"[^A-Za-z0-9._-]", "_", name)),
            CorpusOptions(provider=provider, model=model, seed_decisions=False),
        )
        try:
            golden = corpus.dataset.golden_decisions()
            sessions = D.golden_sessions(corpus.services, golden)
            if opts.max_sessions:
                sessions = sessions[: opts.max_sessions]
            embed = None if provider == "fake" else corpus.services.embedder.embed_documents
            if kind == "heuristic":
                res = _run_heuristic_decisions(corpus, name, desc, sessions, embed)
            else:
                gateway = _decision_gateway(corpus, kind, llm, opts.ollama_model)
                opts.log_fn(f"{name}: consolidating {len(sessions)} sessions")
                res = D.run_decisions(
                    name,
                    desc,
                    corpus.services,
                    gateway,
                    config=D.DecisionsEvalConfig(
                        golden=golden,
                        sessions=sessions,
                        embed=embed,
                        params={
                            "prompt_version": PROMPT_VERSION,
                            "llm_model": opts.ollama_model or "",
                        },
                        progress=partial(_progress, opts.log_fn, name),
                    ),
                )
            out.append(res)
            opts.log_fn(f"  {name}: {res.metrics}")
        finally:
            corpus.close()
    return out


def _progress(log_fn: Callable[[str], None], name: str, i: int, n: int) -> None:
    if i % PROGRESS_STEP == 0:
        log_fn(f"  {name}: {i}/{n}")
