"""Command line interface (`memkeep ...`)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from memkeep.config import Settings, load_settings

app = typer.Typer(
    name="memkeep",
    help="Local-first unified memory for coding agents, exposed over MCP.",
    no_args_is_help=True,
    add_completion=False,
)

ConfigOpt = Annotated[Path | None, typer.Option("--config", help="Path to a config TOML file.")]
DataDirOpt = Annotated[Path | None, typer.Option("--data-dir", help="memkeep data directory.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]


@app.callback()
def _root() -> None:
    """memkeep command group."""
    import sys

    # Windows consoles and pipes default to a legacy code page; our output is UTF-8 text/JSON.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
            reconfigure(encoding="utf-8", errors="replace")


def _settings(config: Path | None, data_dir: Path | None, **extra: Any) -> Settings:
    overrides: dict[str, Any] = {k: v for k, v in extra.items() if v is not None}
    if data_dir is not None:
        overrides["data_dir"] = data_dir
    return load_settings(config, overrides)


def _echo_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


@app.command()
def doctor(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    homes: Annotated[
        list[Path] | None, typer.Option("--homes", help="Scan these home dirs instead.")
    ] = None,
    as_json: JsonOpt = False,
) -> None:
    """Check agent homes, transcript counts, CLI versions and environment warnings."""
    from memkeep.doctor import build_report, render_text

    report = build_report(_settings(config, data_dir), homes)
    if as_json:
        _echo_json(report)
    else:
        typer.echo(render_text(report))


HomesOpt = Annotated[
    list[Path] | None, typer.Option("--homes", help="Scan these home dirs instead of ~.")
]
EmbedderOpt = Annotated[
    str | None,
    typer.Option("--embedder", help="Embedding provider: sentence_transformers | ollama | fake."),
]


@app.command()
def ingest(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    homes: HomesOpt = None,
    full: Annotated[bool, typer.Option("--full", help="Re-read every file from byte 0.")] = False,
    embedder: EmbedderOpt = None,
    no_embed: Annotated[bool, typer.Option("--no-embed", help="Skip the embedding step.")] = False,
    profile: Annotated[bool, typer.Option("--profile", help="Print timings.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Ingest agent transcripts into the local index (needs the index lock)."""
    import time

    from memkeep.daemon import DaemonBusyError, DaemonLock, build_services
    from memkeep.eval.latency import peak_rss_mb
    from memkeep.paths import discover_agent_roots

    extra: dict[str, Any] = {}
    if embedder:
        extra["embedding"] = {"provider": embedder}
    settings = _settings(config, data_dir, **extra)
    lock = DaemonLock(settings.resolved_data_dir)
    try:
        lock.acquire()
    except DaemonBusyError:
        typer.echo("error: the memkeep daemon owns this data dir; it ingests by itself", err=True)
        raise typer.Exit(2) from None
    try:
        svc = build_services(settings)
        roots = discover_agent_roots(homes, extra_roots=settings.sources.extra_roots)
        t0 = time.perf_counter()
        stats = svc.pipeline.ingest_all(roots, full=full)
        t_ingest = time.perf_counter() - t0
        embedded = 0
        if not no_embed:
            embedded = svc.embed_pending()
        t_total = time.perf_counter() - t0
        payload = {k: v for k, v in vars(stats).items() if k != "errors"}
        payload["files_error_codes"] = sorted(set(stats.errors.values()))
        payload["chunks_embedded_now"] = embedded
        if profile:
            payload["profile"] = {
                "ingest_s": round(t_ingest, 3),
                "embed_s": round(t_total - t_ingest, 3),
                "mb_per_s": round(stats.bytes_read / 1e6 / t_ingest, 2) if t_ingest else None,
                "peak_rss_mb": peak_rss_mb(),
            }
        svc.close()
    finally:
        lock.release()
    if as_json:
        _echo_json(payload)
    else:
        typer.echo(
            f"files: {stats.files_seen} seen, {stats.files_ingested} ingested, "
            f"{stats.files_unchanged} unchanged, {stats.files_error} errors; "
            f"messages: {stats.messages_upserted}; chunks: +{stats.chunks_inserted} "
            f"-{stats.chunks_deleted}; embedded: {embedded}; {stats.duration_s:.1f}s"
        )
    if stats.files_error:
        raise typer.Exit(1)


def status_payload(settings: Settings) -> dict[str, Any]:
    from memkeep import __version__
    from memkeep.daemon import DB_FILE
    from memkeep.parsers.registry import parser_versions
    from memkeep.store.db import Database
    from memkeep.store.repo import Store
    from memkeep.timeutil import parse_ts, utcnow

    db_path = settings.resolved_data_dir / DB_FILE
    if not db_path.exists():
        return {"initialized": False, "data_dir": str(settings.resolved_data_dir)}
    db = Database(db_path, read_only=True)
    try:
        counts = Store(db).counts()
    finally:
        db.close()
    last = parse_ts(counts.get("last_ingest_at"))
    return {
        "initialized": True,
        "data_dir": str(settings.resolved_data_dir),
        **counts,
        "index_lag_seconds": round((utcnow() - last).total_seconds(), 1) if last else None,
        "offline": settings.privacy.offline,
        "llm_provider": settings.llm.provider,
        "versions": {"memkeep": __version__, "parsers": parser_versions()},
    }


STATUS_KEYS = (
    "files_tracked",
    "files_error",
    "sessions",
    "sessions_main",
    "messages",
    "chunks",
    "chunks_embedded",
    "embed_queue",
    "decisions",
    "last_ingest_at",
    "index_lag_seconds",
)


def _print_status(payload: dict[str, Any]) -> None:
    if not payload["initialized"]:
        typer.echo(f"no index yet in {payload['data_dir']} (run `memkeep ingest`)")
        return
    for key in STATUS_KEYS:
        typer.echo(f"{key:>18}: {payload.get(key)}")


@app.command()
def status(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    as_json: JsonOpt = False,
    watch: Annotated[
        bool, typer.Option("--watch", help="Refresh until Ctrl-C (shows the index catching up).")
    ] = False,
    interval: Annotated[float, typer.Option("--interval", min=0.2, help="Seconds.")] = 2.0,
) -> None:
    """Index counters (read-only; safe while the daemon runs)."""
    import time

    settings = _settings(config, data_dir)
    if watch:
        try:
            while True:
                typer.echo("\x1b[2J\x1b[H", nl=False)  # clear the terminal
                _print_status(status_payload(settings))
                time.sleep(interval)
        except KeyboardInterrupt:
            raise typer.Exit(0) from None
    payload = status_payload(settings)
    if as_json:
        _echo_json(payload)
        return
    _print_status(payload)


OfflineOpt = Annotated[
    bool, typer.Option("--offline", help="Block every non-loopback connection (netguard).")
]


def _with_offline(settings: Settings, offline: bool) -> Settings:
    if offline:
        settings.privacy.offline = True
    if settings.privacy.offline:
        from memkeep import netguard

        netguard.enable()
    return settings


def _passthrough(config: Path | None, data_dir: Path | None, offline: bool) -> list[str]:
    argv: list[str] = []
    if config is not None:
        argv += ["--config", str(config)]
    if data_dir is not None:
        argv += ["--data-dir", str(data_dir)]
    if offline:
        argv.append("--offline")
    return argv


@app.command()
def serve(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    homes: HomesOpt = None,
    port: Annotated[
        int | None, typer.Option("--port", help="Loopback port (default 8765).")
    ] = None,
    detach: Annotated[
        bool, typer.Option("--detach", help="Start in the background and return.")
    ] = False,
    no_watch: Annotated[
        bool, typer.Option("--no-watch", help="Poll only, no file watcher.")
    ] = False,
    embedder: EmbedderOpt = None,
    offline: OfflineOpt = False,
) -> None:
    """Run the daemon: watcher + ingestion + embeddings + web app + MCP over HTTP (/mcp)."""
    from memkeep.daemon import DaemonBusyError
    from memkeep.daemon import serve as run_daemon
    from memkeep.paths import discover_agent_roots

    extra: dict[str, Any] = {"embedding": {"provider": embedder}} if embedder else {}
    settings = _with_offline(_settings(config, data_dir, **extra), offline)
    if detach:
        from memkeep.mcp_server.stdio_shim import HttpBackend, daemon_url, spawn_daemon, wait_for

        argv = ["serve", *_passthrough(config, data_dir, offline)]
        argv += [a for h in homes or [] for a in ("--homes", str(h))]
        argv += ["--port", str(port)] if port else []
        argv += ["--no-watch"] if no_watch else []
        argv += ["--embedder", embedder] if embedder else []
        spawn_daemon(argv, settings.resolved_data_dir / "logs" / "daemon.log")
        if port:
            settings.server.port = port
        probe = HttpBackend(daemon_url(settings), None)
        ok = wait_for(probe.ping, 15.0)
        probe.close()
        typer.echo(
            "daemon started" if ok else "daemon did not answer within 15 s (see logs/daemon.log)"
        )
        raise typer.Exit(0 if ok else 1)
    roots = discover_agent_roots(homes, extra_roots=settings.sources.extra_roots)
    try:
        run_daemon(settings, roots=roots, port=port, watch=not no_watch)
    except DaemonBusyError:
        typer.echo("error: another memkeep daemon already owns this data dir", err=True)
        raise typer.Exit(2) from None


@app.command()
def mcp(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    no_autostart: Annotated[
        bool, typer.Option("--no-autostart", help="Never start the daemon; degrade instead.")
    ] = False,
    offline: OfflineOpt = False,
    no_v1: Annotated[
        bool, typer.Option("--no-v1", help="Expose only the six MVP tools (no decision tools).")
    ] = False,
) -> None:
    """MCP server over stdio (the command to register in Claude Code, Codex and Gemini)."""
    from memkeep.mcp_server.stdio_shim import run_stdio

    settings = _with_offline(_settings(config, data_dir), offline)
    run_stdio(
        settings,
        autostart=not no_autostart,
        serve_argv=["serve", *_passthrough(config, data_dir, offline)],
        v1=not no_v1,
    )


class _Opened:
    """A backend for one CLI command: the daemon (HTTP) when it runs, otherwise the local
    index under the lock, otherwise (lock busy, daemon silent) the read-only degraded mode."""

    def __init__(self, settings: Settings) -> None:
        import os

        from memkeep.backend import LocalBackend
        from memkeep.daemon import DaemonBusyError, DaemonLock, build_services
        from memkeep.mcp_server.stdio_shim import HttpBackend, daemon_url, degraded_backend
        from memkeep.web.security import read_token

        self.lock: Any = None
        self.services: Any = None
        self.remote = False
        http = HttpBackend(
            daemon_url(settings), read_token(settings.resolved_data_dir), cwd=os.getcwd()
        )
        if http.ping():
            self.backend: Any = http
            self.remote = True
            return
        http.close()
        lock = DaemonLock(settings.resolved_data_dir)
        try:
            lock.acquire()
        except DaemonBusyError:
            self.backend = degraded_backend(settings, os.getcwd())
            return
        self.lock = lock
        self.services = build_services(settings)
        self.backend = LocalBackend(self.services, fallback_cwd=os.getcwd())

    def close(self) -> None:
        if self.services is not None:
            self.services.close()
        if self.lock is not None:
            self.lock.release()


def _fail(exc: Exception) -> typer.Exit:
    from memkeep.models.tools import MemkeepToolError

    if isinstance(exc, MemkeepToolError):
        typer.echo(f"error: {exc.code}: {exc.message}", err=True)
        for c in exc.candidates:
            typer.echo(f"  - {c}", err=True)
        return typer.Exit(2)
    raise exc


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="What to look for (2 to 500 characters).")],
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    repo: Annotated[str | None, typer.Option("--repo", help="repo_id, name or path.")] = None,
    branch: Annotated[str | None, typer.Option("--branch", help='Branch or "@current".')] = None,
    mode: Annotated[str, typer.Option("--mode", help="hybrid | lexical | semantic")] = "hybrid",
    limit: Annotated[int, typer.Option("--limit", min=1, max=50)] = 8,
    include_superseded: Annotated[bool, typer.Option("--include-superseded")] = False,
    offline: OfflineOpt = False,
    as_json: JsonOpt = False,
) -> None:
    """Search the memory from the terminal (same contract as the search_memory tool)."""
    from memkeep.models.search import SearchMemoryInput

    settings = _with_offline(_settings(config, data_dir), offline)
    opened = _Opened(settings)
    try:
        req = SearchMemoryInput.model_validate(
            {
                "query": query,
                "repo": repo,
                "branch": branch,
                "mode": mode,
                "limit": limit,
                "include_superseded": include_superseded,
            }
        )
        res = opened.backend.search(req)
    except Exception as exc:
        raise _fail(exc) from None
    finally:
        opened.close()
    if as_json:
        typer.echo(res.model_dump_json(indent=2))
        return
    typer.echo(f"{res.resolved_repo.name} · {res.mode_used}{' · degraded' if res.degraded else ''}")
    for w in res.warnings:
        typer.echo(f"! {w}")
    for h in res.hits:
        status = f" [{h.status}]" if h.status else ""
        typer.echo(
            f"{h.rank:>2}. {h.kind}{status} {h.title or h.id}  ({h.agent}, {h.branch or '?'})"
        )
        typer.echo("    " + " ".join(h.snippet.split())[:240])


@app.command()
def handoff(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    repo: Annotated[str | None, typer.Option("--repo", help="repo_id, name or path.")] = None,
    branch: Annotated[
        str | None, typer.Option("--branch", help='Branch; default "@current".')
    ] = "@current",
    session_id: Annotated[
        str | None, typer.Option("--session", help="Force the base session.")
    ] = None,
    max_tokens: Annotated[int, typer.Option("--max-tokens", min=500, max=8000)] = 4000,
    offline: OfflineOpt = False,
    as_json: JsonOpt = False,
) -> None:
    """Print the handoff document for the current repo/branch (same as get_handoff)."""
    from memkeep.models.handoff import HandoffInput

    settings = _with_offline(_settings(config, data_dir), offline)
    opened = _Opened(settings)
    try:
        req = HandoffInput(
            repo=repo, branch=branch or None, session_id=session_id, max_tokens=max_tokens
        )
        out = opened.backend.handoff(req)
    except Exception as exc:
        raise _fail(exc) from None
    finally:
        opened.close()
    if as_json:
        typer.echo(out.model_dump_json(indent=2))
    else:
        typer.echo(out.markdown or "")


@app.command()
def forget(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    session_id: Annotated[str | None, typer.Option("--session", help="Session to delete.")] = None,
    repo: Annotated[
        str | None, typer.Option("--repo", help="Repository to delete entirely.")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation.")] = False,
) -> None:
    """Delete a session or a repository from the index and tombstone it (never re-ingested)."""
    if bool(session_id) == bool(repo):
        typer.echo("error: pass exactly one of --session or --repo", err=True)
        raise typer.Exit(2)
    target = f"session {session_id}" if session_id else f"repository {repo}"
    if not yes and not typer.confirm(f"Delete {target} from the memkeep index?"):
        raise typer.Exit(1)
    settings = _settings(config, data_dir)
    opened = _Opened(settings)
    try:
        if opened.remote:
            if repo:
                typer.echo("error: stop the daemon to forget a whole repository", err=True)
                raise typer.Exit(2)
            resp = opened.backend.client.delete(f"/api/sessions/{session_id}")
            if resp.status_code >= 400:
                typer.echo(f"error: {resp.json().get('code', resp.status_code)}", err=True)
                raise typer.Exit(2)
            stats = resp.json()
        else:
            if opened.services is None:
                typer.echo("error: the index is locked by a daemon that does not answer", err=True)
                raise typer.Exit(2)
            stats = opened.backend.forget(session_id=session_id, repo=repo)
    except typer.Exit:
        raise
    except Exception as exc:
        raise _fail(exc) from None
    finally:
        opened.close()
    _echo_json(stats)


@app.command()
def export(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    repo: Annotated[str, typer.Option("--repo", help="Repository id or name.")] = "",
    fmt: Annotated[str, typer.Option("--format", help="Only 'jsonl' is supported.")] = "jsonl",
    out: Annotated[Path | None, typer.Option("--out", help="Destination file.")] = None,
) -> None:
    """Export one repository (sessions, messages, decisions) as JSON Lines."""
    from memkeep.daemon import DB_FILE
    from memkeep.portability import ExportError, export_repo

    if fmt != "jsonl" or not repo:
        typer.echo("error: use --repo <id|name> and --format jsonl", err=True)
        raise typer.Exit(2)
    settings = _settings(config, data_dir)
    target = out or Path(f"memkeep-export-{repo}.jsonl")
    try:
        counts = export_repo(settings.resolved_data_dir / DB_FILE, repo, target)
    except ExportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    _echo_json({"out": str(target), **counts})


@app.command()
def backup(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    out: Annotated[Path | None, typer.Option("--out", help="Destination .db file.")] = None,
) -> None:
    """Snapshot the SQLite store with VACUUM INTO (vector/BM25 indexes are rebuilt on demand)."""
    from datetime import UTC, datetime

    from memkeep.daemon import DB_FILE
    from memkeep.portability import ExportError, backup_database

    settings = _settings(config, data_dir)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = out or (settings.resolved_data_dir / "backups" / f"memkeep-{stamp}.db")
    try:
        done = backup_database(settings.resolved_data_dir / DB_FILE, target)
    except ExportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    _echo_json({"backup": str(done), "bytes": done.stat().st_size})


@app.command("seed-demo")
def seed_demo(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    dataset: Annotated[Path, typer.Option("--dataset", help="Synthetic dataset directory.")] = Path(
        "datasets/synthetic/v1"
    ),
    embedder: EmbedderOpt = "fake",
) -> None:
    """Ingest the synthetic dataset and load its golden decisions (demo stack, idempotent)."""
    from memkeep.daemon import DaemonBusyError, DaemonLock, build_services
    from memkeep.eval.corpus import seed_golden_decisions
    from memkeep.paths import discover_agent_roots

    golden_file = dataset / "golden_decisions.jsonl"
    if not (dataset / "homes").is_dir() or not golden_file.is_file():
        typer.echo(f"error: {dataset} is not a synthetic dataset", err=True)
        raise typer.Exit(2)
    golden = [
        json.loads(line) for line in golden_file.read_text(encoding="utf-8").splitlines() if line
    ]
    settings = _settings(
        config, data_dir, **({"embedding": {"provider": embedder}} if embedder else {})
    )
    lock = DaemonLock(settings.resolved_data_dir)
    try:
        lock.acquire()
    except DaemonBusyError:
        typer.echo("error: the memkeep daemon owns this data dir", err=True)
        raise typer.Exit(2) from None
    try:
        svc = build_services(settings)
        svc.pipeline.ingest_all(discover_agent_roots([dataset / "homes"]), full=False)
        todo = [g for g in golden if svc.decisions.get(g["decision_id"]) is None]
        seeded = seed_golden_decisions(svc, todo) if todo else 0
        embedded = svc.embed_pending()
        svc.close()
    finally:
        lock.release()
    _echo_json({"decisions_seeded": seeded, "chunks_embedded": embedded})


@app.command()
def stop(config: ConfigOpt = None, data_dir: DataDirOpt = None) -> None:
    """Stop the daemon that owns this data dir (only a process whose command line is memkeep's)."""
    import psutil

    from memkeep.daemon import STATE_FILE, read_state

    settings = _settings(config, data_dir)
    state = read_state(settings.resolved_data_dir)
    pid = int(state["pid"]) if state and "pid" in state else None
    if pid is None or not psutil.pid_exists(pid):
        (settings.resolved_data_dir / STATE_FILE).unlink(missing_ok=True)
        typer.echo("no daemon running")
        raise typer.Exit(1)
    proc = psutil.Process(pid)
    try:
        cmdline = " ".join(proc.cmdline()).lower()
    except psutil.Error:
        cmdline = ""
    if "memkeep" not in cmdline or " serve" not in cmdline:
        typer.echo(f"error: pid {pid} is not a memkeep process; not touching it", err=True)
        raise typer.Exit(2)
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except psutil.TimeoutExpired:
        proc.kill()
    typer.echo("daemon stopped")


@app.command()
def ui(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    no_browser: Annotated[bool, typer.Option("--no-browser", help="Only print the URL.")] = False,
) -> None:
    """Open the web UI (logs the browser in with the local token)."""
    import webbrowser

    from memkeep.mcp_server.stdio_shim import HttpBackend, daemon_url
    from memkeep.web.security import read_token

    settings = _settings(config, data_dir)
    base = daemon_url(settings)
    probe = HttpBackend(base, None)
    up = probe.ping()
    probe.close()
    token = read_token(settings.resolved_data_dir)
    if not up or not token:
        typer.echo("the daemon is not running: start it with `memkeep serve --detach`", err=True)
        raise typer.Exit(1)
    url = f"{base}/login?token={token}"
    if no_browser:
        typer.echo(url)
    else:
        webbrowser.open(url)
        typer.echo(f"opened {base}")


bench_app = typer.Typer(help="Latency and memory benchmarks (RNF-01, RNF-03, RNF-06).")
app.add_typer(bench_app, name="bench")

DEFAULT_QUERIES = Path("datasets/synthetic/v1/golden_queries.jsonl")
QueriesOpt = Annotated[
    Path, typer.Option("--queries", help="JSONL with `query` and optional `filters`.")
]
RepeatOpt = Annotated[int, typer.Option("--repeat", min=1, max=100)]


def _bench_settings(config: Path | None, data_dir: Path | None, embedder: str | None) -> Settings:
    return _settings(config, data_dir, embedding={"provider": embedder} if embedder else None)


def _bench_out(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        _echo_json(payload)
        return
    for key, value in payload.items():
        typer.echo(f"{key}: {value}")


@bench_app.command("latency")
def bench_latency(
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
    from memkeep.eval.latency import bench_search, load_queries, peak_rss_mb

    settings = _with_offline(_bench_settings(config, data_dir, embedder), offline)
    opened = _Opened(settings)
    try:
        payload = bench_search(
            opened.backend, load_queries(queries), mode=mode, rerank=rerank, repeat=repeat
        )
    finally:
        opened.close()
    payload["via"] = "daemon-http" if opened.remote else "in-process"
    payload["peak_rss_mb"] = None if opened.remote else peak_rss_mb()
    _bench_out(payload, as_json)


@bench_app.command("handoff")
def bench_handoff_cmd(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    queries: QueriesOpt = DEFAULT_QUERIES,
    repeat: RepeatOpt = 3,
    embedder: EmbedderOpt = None,
    offline: OfflineOpt = False,
    as_json: JsonOpt = False,
) -> None:
    """get_handoff latency for every distinct (repo, branch) scope of the query file."""
    from memkeep.eval.latency import bench_handoff, load_queries

    scopes: dict[tuple[str, str | None], None] = {}
    for q in load_queries(queries):
        f = q.get("filters") or {}
        if f.get("repo"):
            scopes[(f["repo"], f.get("branch"))] = None
    settings = _with_offline(_bench_settings(config, data_dir, embedder), offline)
    opened = _Opened(settings)
    try:
        payload = bench_handoff(opened.backend, list(scopes), repeat=repeat)
    finally:
        opened.close()
    payload["via"] = "daemon-http" if opened.remote else "in-process"
    _bench_out(payload, as_json)


@bench_app.command("memory")
def bench_memory(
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
    """Resident memory: of the running daemon if there is one, else of an in-process index
    with the vector store and embedder loaded by one hybrid search."""
    import psutil

    from memkeep.daemon import read_state
    from memkeep.eval.latency import peak_rss_mb, rss_mb
    from memkeep.models.search import SearchMemoryInput

    settings = _with_offline(_bench_settings(config, data_dir, embedder), offline)
    state = read_state(settings.resolved_data_dir)
    if state and state.get("pid"):
        try:
            proc = psutil.Process(int(state["pid"]))
            info = proc.memory_info()
            peak = getattr(info, "peak_wset", None)
            payload: dict[str, Any] = {
                "target": "daemon",
                "pid": proc.pid,
                "rss_mb": round(info.rss / 2**20, 1),
                "peak_rss_mb": round(peak / 2**20, 1) if peak else None,
            }
            _bench_out(payload, as_json)
            return
        except (psutil.Error, ValueError):
            pass
    before = rss_mb()
    opened = _Opened(settings)
    try:
        if opened.remote:
            typer.echo("error: the daemon answers but daemon.json has no live pid", err=True)
            raise typer.Exit(2)
        req = SearchMemoryInput.model_validate({"query": query, "repo": repo, "mode": "hybrid"})
        try:
            mode_used = opened.backend.search(req).mode_used
        except Exception as exc:
            raise _fail(exc) from None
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


@app.command()
def consolidate(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    repo: Annotated[str | None, typer.Option("--repo", help="repo_id, name or path.")] = None,
    session: Annotated[str | None, typer.Option("--session", help="One session id.")] = None,
    limit: Annotated[int | None, typer.Option("--limit", min=1)] = None,
    as_json: JsonOpt = False,
) -> None:
    """Extract and supersede technical decisions from indexed sessions (local LLM by default).

    With the daemon running the work is queued (it answers 202); otherwise it runs here and
    stops when a cloud quota is spent: run it again to resume from the checkpoint."""
    settings = _settings(config, data_dir)
    opened = _Opened(settings)
    try:
        if opened.remote:
            out = opened.backend.consolidate_async(repo, session, limit)
        else:
            out = opened.backend.consolidate(repo, session, limit)
    except Exception as exc:
        raise _fail(exc) from None
    finally:
        opened.close()
    if as_json:
        _echo_json(out.model_dump(mode="json"))
        return
    if out.queued:
        typer.echo(f"queued {len(out.queued)} sessions in the daemon")
    for r in out.results:
        typer.echo(f"{r['session_id']}: {r['status']} {r.get('stats') or ''}")
    if not out.queued and not out.results:
        typer.echo("nothing to consolidate")


eval_app = typer.Typer(help="Evaluation suites (PRD 6): retrieval, decisions, redaction, handoff.")
app.add_typer(eval_app, name="eval")
DatasetOpt = Annotated[Path, typer.Option("--dataset", help="Synthetic dataset directory.")]
MlflowOpt = Annotated[
    str | None, typer.Option("--mlflow", help="MLflow tracking URI, e.g. sqlite:///mlruns.db")
]


@eval_app.command("all")
def eval_all(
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
    from memkeep.eval.guard import CloudDatasetError
    from memkeep.eval.runner import SUITES, ci_baseline_payload, run_eval
    from memkeep.eval.tracking import Tracker

    if profile not in ("smoke", "full"):
        typer.echo("error: --profile must be smoke or full", err=True)
        raise typer.Exit(2)
    chosen = tuple(x.strip() for x in suites.split(",") if x.strip())
    if bad := [x for x in chosen if x not in SUITES]:
        typer.echo(f"error: unknown suites {bad}; choose from {list(SUITES)}", err=True)
        raise typer.Exit(2)
    base = None
    if baseline is not None and baseline.is_file():
        base = json.loads(baseline.read_text("utf-8"))
    log_fn = (lambda m: None) if as_json else (lambda m: typer.echo(m, err=True))
    try:
        result = run_eval(
            dataset=dataset,
            profile=profile,
            tracker=Tracker(mlflow),
            settings=_settings(config, None),
            suites=chosen,
            scratch=scratch,
            embedder=embedder,
            llm_provider=llm_provider,
            ollama_model=ollama_model,
            max_sessions=max_sessions,
            distractors=distractors,
            baseline=base,
            log_fn=log_fn,
        )
    except CloudDatasetError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    summary = result.summary()
    if write_baseline is not None:
        write_baseline.parent.mkdir(parents=True, exist_ok=True)
        write_baseline.write_text(
            json.dumps(ci_baseline_payload(result), indent=2, sort_keys=True) + "\n", "utf-8"
        )
    if report is not None:
        payload = {**summary, "_details": result.details()}
        report.write_text(json.dumps(payload, indent=2, default=str) + "\n", "utf-8")
    if as_json:
        _echo_json({"summary": summary, "failures": result.failures})
    else:
        for suite, items in summary.items():
            typer.echo(f"[{suite}]")
            for name, m in items.items():
                typer.echo(f"  {name}: {m}")
    for msg in result.failures:
        typer.echo(msg, err=True)
    if result.failures:
        raise typer.Exit(1)


@eval_app.command("compare")
def eval_compare(
    experiment: Annotated[str, typer.Option("--experiment")] = "memkeep-retrieval",
    metric: Annotated[str, typer.Option("--metric")] = "ndcg_at_10",
    mlflow: MlflowOpt = "sqlite:///mlruns.db",
    as_json: JsonOpt = False,
) -> None:
    """Table of the latest run of each experiment id (B0, B1, ... H4) for one metric."""
    from memkeep.eval.tracking import compare

    rows = compare(mlflow or "sqlite:///mlruns.db", experiment, metric)
    if as_json:
        _echo_json([{"id": n, "metric": metric, "value": v, "description": d} for n, v, d in rows])
        return
    typer.echo(f"{'id':<6} {metric:<14} description")
    for name, value, desc in rows:
        shown = "-" if value is None else f"{value:.4f}"
        typer.echo(f"{name:<6} {shown:<14} {desc}")


def main() -> None:  # pragma: no cover - console entry point
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
