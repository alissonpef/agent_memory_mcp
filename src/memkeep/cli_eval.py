"""Benchmark and evaluation CLI subcommands (`memkeep bench ...`, `memkeep eval ...`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import psutil
import typer

from memkeep.cli_ops import (
    ConfigOpt,
    DataDirOpt,
    EmbedderOpt,
    JsonOpt,
    OfflineOpt,
    OpenedBackend,
    cli_settings,
    echo_json,
    fail_exit,
    with_offline,
)
from memkeep.config import Settings
from memkeep.daemon import read_state
from memkeep.eval.latency import (
    BenchSearchOptions,
    bench_handoff,
    bench_search,
    load_queries,
    peak_rss_mb,
    rss_mb,
)
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import MemkeepToolError

bench_app = typer.Typer(help="Latency and memory benchmarks (RNF-01, RNF-03, RNF-06).")
eval_app = typer.Typer(help="Evaluation suites (PRD 6): retrieval, decisions, redaction, handoff.")

DEFAULT_QUERIES = Path("datasets/synthetic/v1/golden_queries.jsonl")
DEFAULT_MLFLOW_URI = "sqlite:///mlruns.db"
BYTES_PER_MIB = 2**20

QueriesOpt = Annotated[
    Path, typer.Option("--queries", help="JSONL with `query` and optional `filters`.")
]
RepeatOpt = Annotated[int, typer.Option("--repeat", min=1, max=100)]
DatasetOpt = Annotated[Path, typer.Option("--dataset", help="Synthetic dataset directory.")]
MlflowOpt = Annotated[
    str | None, typer.Option("--mlflow", help="MLflow tracking URI, e.g. sqlite:///mlruns.db")
]


def _bench_settings(config: Path | None, data_dir: Path | None, embedder: str | None) -> Settings:
    return cli_settings(config, data_dir, embedding={"provider": embedder} if embedder else None)


def _bench_out(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        echo_json(payload)
        return
    for key, value in payload.items():
        typer.echo(f"{key}: {value}")


@bench_app.command("latency")
def bench_latency(  # noqa: PLR0913  # Typer CLI options
    *,
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    queries: QueriesOpt = DEFAULT_QUERIES,
    mode: Annotated[str, typer.Option("--mode", help="hybrid | lexical | semantic")] = "hybrid",
    rerank: Annotated[str, typer.Option("--rerank", help="off | on | auto")] = "off",
    repeat: RepeatOpt = 5,
    embedder: EmbedderOpt = None,
    offline: OfflineOpt = False,
    as_json: JsonOpt = False,
) -> None:
    """search_memory latency over a query file (p50/p95 in ms)."""
    settings = with_offline(_bench_settings(config, data_dir, embedder), offline)
    opened = OpenedBackend(settings)
    try:
        payload = bench_search(
            opened.backend,
            load_queries(queries),
            BenchSearchOptions(mode=mode, rerank=rerank, repeat=repeat),
        )
    finally:
        opened.close()
    payload["via"] = "daemon-http" if opened.remote else "in-process"
    payload["peak_rss_mb"] = None if opened.remote else peak_rss_mb()
    _bench_out(payload, as_json)


@bench_app.command("handoff")
def bench_handoff_cmd(  # noqa: PLR0913  # Typer CLI options
    *,
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    queries: QueriesOpt = DEFAULT_QUERIES,
    repeat: RepeatOpt = 3,
    embedder: EmbedderOpt = None,
    offline: OfflineOpt = False,
    as_json: JsonOpt = False,
) -> None:
    """get_handoff latency for every distinct (repo, branch) scope of the query file."""
    scopes: dict[tuple[str, str | None], None] = {}
    for q in load_queries(queries):
        f = q.get("filters") or {}
        if f.get("repo"):
            scopes[(f["repo"], f.get("branch"))] = None
    settings = with_offline(_bench_settings(config, data_dir, embedder), offline)
    opened = OpenedBackend(settings)
    try:
        payload = bench_handoff(opened.backend, list(scopes), repeat=repeat)
    finally:
        opened.close()
    payload["via"] = "daemon-http" if opened.remote else "in-process"
    _bench_out(payload, as_json)


def _daemon_memory_payload(settings: Settings) -> dict[str, Any] | None:
    state = read_state(settings.resolved_data_dir)
    if not state or not state.get("pid"):
        return None
    try:
        proc = psutil.Process(int(state["pid"]))
        info = proc.memory_info()
    except (psutil.Error, ValueError):
        return None
    peak = getattr(info, "peak_wset", None)
    return {
        "target": "daemon",
        "pid": proc.pid,
        "rss_mb": round(info.rss / BYTES_PER_MIB, 1),
        "peak_rss_mb": round(peak / BYTES_PER_MIB, 1) if peak else None,
    }


@bench_app.command("memory")
def bench_memory(  # noqa: PLR0913  # Typer CLI options
    *,
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    query: Annotated[str, typer.Option("--query", help="Query used to load the models.")] = (
        "vector store decision"
    ),
    repo: Annotated[str | None, typer.Option("--repo", help="repo_id, name or path.")] = None,
    embedder: EmbedderOpt = None,
    offline: OfflineOpt = False,
    as_json: JsonOpt = False,
) -> None:
    """Resident memory of the daemon if running, else of an in-process index."""
    settings = with_offline(_bench_settings(config, data_dir, embedder), offline)
    if daemon_payload := _daemon_memory_payload(settings):
        _bench_out(daemon_payload, as_json)
        return
    before = rss_mb()
    opened = OpenedBackend(settings)
    try:
        if opened.remote:
            typer.echo("error: the daemon answers but daemon.json has no live pid", err=True)
            raise typer.Exit(2)
        req = SearchMemoryInput.model_validate({"query": query, "repo": repo, "mode": "hybrid"})
        try:
            mode_used = opened.backend.search(req).mode_used
        except MemkeepToolError as exc:
            raise fail_exit(exc) from None
        payload = {
            "target": "in-process",
            "mode_used": mode_used,
            "rss_before_mb": before,
            "rss_loaded_mb": rss_mb(),
            "peak_rss_mb": peak_rss_mb(),
        }
    finally:
        opened.close()
    _bench_out(payload, as_json)


def _write_eval_outputs(
    result: Any,
    summary: dict[str, Any],
    *,
    write_baseline: Path | None,
    report: Path | None,
    as_json: bool,
) -> None:
    from memkeep.eval.runner import ci_baseline_payload  # noqa: PLC0415  # optional [eval] extra

    if write_baseline is not None:
        write_baseline.parent.mkdir(parents=True, exist_ok=True)
        write_baseline.write_text(
            json.dumps(ci_baseline_payload(result), indent=2, sort_keys=True) + "\n", "utf-8"
        )
    if report is not None:
        payload = {**summary, "_details": result.details()}
        report.write_text(json.dumps(payload, indent=2, default=str) + "\n", "utf-8")
    if as_json:
        echo_json({"summary": summary, "failures": result.failures})
        return
    for suite, items in summary.items():
        typer.echo(f"[{suite}]")
        for name, metrics in items.items():
            typer.echo(f"  {name}: {metrics}")


@eval_app.command("all")
def eval_all(  # noqa: PLR0913  # Typer CLI options
    *,
    config: ConfigOpt = None,
    dataset: DatasetOpt = Path("datasets/synthetic/v1"),
    profile: Annotated[str, typer.Option("--profile", help="smoke | full")] = "smoke",
    mlflow: MlflowOpt = None,
    suites: Annotated[
        str, typer.Option("--suites", help="comma list of retrieval,redaction,decisions,handoff")
    ] = "retrieval,redaction,decisions,handoff",
    embedder: EmbedderOpt = None,
    llm_provider: Annotated[
        str | None, typer.Option("--llm-provider", help="fake | ollama | gemini (synthetic only)")
    ] = None,
    ollama_model: Annotated[str | None, typer.Option("--ollama-model")] = None,
    max_sessions: Annotated[int | None, typer.Option("--max-sessions", min=1)] = None,
    scratch: Annotated[Path | None, typer.Option("--scratch", help="Working directory.")] = None,
    distractors: Annotated[
        Path | None,
        typer.Option("--distractors", help="Extra homes dir ingested as noise (convert_swe_traj)."),
    ] = None,
    baseline: Annotated[
        Path | None, typer.Option("--baseline", help="Baseline JSON for the regression gate.")
    ] = None,
    write_baseline: Annotated[
        Path | None, typer.Option("--write-baseline", help="Write the retrieval baseline here.")
    ] = None,
    report: Annotated[Path | None, typer.Option("--report", help="Write the JSON report.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Run the eval of a profile over the synthetic dataset. ``smoke`` is offline (CI gates)."""
    from memkeep.eval.guard import CloudDatasetError  # noqa: PLC0415  # optional [eval] extra
    from memkeep.eval.runner import (  # noqa: PLC0415  # optional [eval] extra
        SUITES,
        EvalRunOptions,
        run_eval,
    )
    from memkeep.eval.tracking import Tracker  # noqa: PLC0415  # optional [eval] extra

    if profile not in ("smoke", "full"):
        typer.echo("error: --profile must be smoke or full", err=True)
        raise typer.Exit(2)
    chosen = tuple(x.strip() for x in suites.split(",") if x.strip())
    if bad := [x for x in chosen if x not in SUITES]:
        typer.echo(f"error: unknown suites {bad}; choose from {list(SUITES)}", err=True)
        raise typer.Exit(2)
    base = (
        json.loads(baseline.read_text("utf-8"))
        if baseline is not None and baseline.is_file()
        else None
    )
    log_fn = (lambda _: None) if as_json else (lambda m: typer.echo(m, err=True))
    try:
        result = run_eval(
            dataset=dataset,
            profile=profile,
            tracker=Tracker(mlflow),
            settings=cli_settings(config, None),
            options=EvalRunOptions(
                suites=chosen,
                scratch=scratch,
                embedder=embedder,
                llm_provider=llm_provider,
                ollama_model=ollama_model,
                max_sessions=max_sessions,
                distractors=distractors,
                baseline=base,
                log_fn=log_fn,
            ),
        )
    except CloudDatasetError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    summary = result.summary()
    _write_eval_outputs(
        result, summary, write_baseline=write_baseline, report=report, as_json=as_json
    )
    for msg in result.failures:
        typer.echo(msg, err=True)
    if result.failures:
        raise typer.Exit(1)


@eval_app.command("compare")
def eval_compare(
    experiment: Annotated[str, typer.Option("--experiment")] = "memkeep-retrieval",
    metric: Annotated[str, typer.Option("--metric")] = "ndcg_at_10",
    mlflow: MlflowOpt = DEFAULT_MLFLOW_URI,
    as_json: JsonOpt = False,
) -> None:
    """Table of the latest run of each experiment id (B0, B1, ... H4) for one metric."""
    from memkeep.eval.tracking import compare  # noqa: PLC0415  # optional [eval] extra

    rows = compare(mlflow or DEFAULT_MLFLOW_URI, experiment, metric)
    if as_json:
        echo_json([{"id": n, "metric": metric, "value": v, "description": d} for n, v, d in rows])
        return
    typer.echo(f"{'id':<6} {metric:<14} description")
    for name, value, desc in rows:
        shown = "-" if value is None else f"{value:.4f}"
        typer.echo(f"{name:<6} {shown:<14} {desc}")


def register_eval_commands(app: typer.Typer) -> None:
    app.add_typer(bench_app, name="bench")
    app.add_typer(eval_app, name="eval")
