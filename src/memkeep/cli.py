"""Command line interface (`memkeep ...`)."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Annotated, Any

import typer

from memkeep import __version__, daemon
from memkeep.cli_eval import register_eval_commands
from memkeep.cli_ops import (
    ConfigOpt,
    DataDirOpt,
    EmbedderOpt,
    HomesOpt,
    JsonOpt,
    OfflineOpt,
    OpenedBackend,
    cli_settings,
    echo_json,
    fail_exit,
    passthrough_flags,
    register_ops_commands,
    with_offline,
)
from memkeep.config import Settings
from memkeep.doctor import build_report, render_text
from memkeep.eval.latency import peak_rss_mb
from memkeep.mcp_server import stdio_shim
from memkeep.models.handoff import HandoffInput
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import MemkeepToolError
from memkeep.parsers.registry import parser_versions
from memkeep.paths import discover_agent_roots
from memkeep.store.db import Database
from memkeep.store.repo import Store
from memkeep.timeutil import parse_ts, utcnow

app = typer.Typer(
    name="memkeep",
    help="Local-first unified memory for coding agents, exposed over MCP.",
    no_args_is_help=True,
    add_completion=False,
)

DETACH_WAIT_S = 15.0
SNIPPET_PREVIEW_CHARS = 240
MB_BYTES = 1e6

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


@app.callback()
def _root() -> None:
    """memkeep command group."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
            reconfigure(encoding="utf-8", errors="replace")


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
    report = build_report(cli_settings(config, data_dir), homes)
    if as_json:
        echo_json(report)
    else:
        typer.echo(render_text(report))


def _execute_ingest(
    settings: Settings,
    homes: list[Path] | None,
    *,
    full: bool,
    no_embed: bool,
    profile: bool,
) -> tuple[Any, int, dict[str, Any]]:
    svc = daemon.build_services(settings)
    roots = discover_agent_roots(homes, extra_roots=settings.sources.extra_roots)
    t0 = time.perf_counter()
    stats = svc.pipeline.ingest_all(roots, full=full)
    t_ingest = time.perf_counter() - t0
    embedded = 0 if no_embed else svc.embed_pending()
    t_total = time.perf_counter() - t0
    payload: dict[str, Any] = {k: v for k, v in vars(stats).items() if k != "errors"}
    payload["files_error_codes"] = sorted(set(stats.errors.values()))
    payload["chunks_embedded_now"] = embedded
    if profile:
        payload["profile"] = {
            "ingest_s": round(t_ingest, 3),
            "embed_s": round(t_total - t_ingest, 3),
            "mb_per_s": round(stats.bytes_read / MB_BYTES / t_ingest, 2) if t_ingest else None,
            "peak_rss_mb": peak_rss_mb(),
        }
    svc.close()
    return stats, embedded, payload


def _ingest_options_ok() -> None:
    return None


@app.command()
def ingest(  # noqa: PLR0913  # Typer CLI options
    *,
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
    extra: dict[str, Any] = {"embedding": {"provider": embedder}} if embedder else {}
    settings = cli_settings(config, data_dir, **extra)
    lock = daemon.DaemonLock(settings.resolved_data_dir)
    try:
        lock.acquire()
    except daemon.DaemonBusyError:
        typer.echo("error: the memkeep daemon owns this data dir; it ingests by itself", err=True)
        raise typer.Exit(2) from None
    try:
        stats, embedded, payload = _execute_ingest(
            settings, homes, full=full, no_embed=no_embed, profile=profile
        )
    finally:
        lock.release()
    if as_json:
        echo_json(payload)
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
    db_path = settings.resolved_data_dir / daemon.DB_FILE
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
    settings = cli_settings(config, data_dir)
    if watch:
        try:
            while True:
                typer.echo("\x1b[2J\x1b[H", nl=False)
                _print_status(status_payload(settings))
                time.sleep(interval)
        except KeyboardInterrupt:
            raise typer.Exit(0) from None
    payload = status_payload(settings)
    if as_json:
        echo_json(payload)
        return
    _print_status(payload)


def _serve_detached(settings: Settings, argv: list[str], port: int | None) -> None:
    stdio_shim.spawn_daemon(argv, settings.resolved_data_dir / "logs" / "daemon.log")
    if port:
        settings.server.port = port
    probe = stdio_shim.HttpBackend(stdio_shim.daemon_url(settings), None)
    ok = stdio_shim.wait_for(probe.ping, DETACH_WAIT_S)
    probe.close()
    typer.echo(
        "daemon started" if ok else "daemon did not answer within 15 s (see logs/daemon.log)"
    )
    raise typer.Exit(0 if ok else 1)


@app.command()
def serve(  # noqa: PLR0913  # Typer CLI options
    *,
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
    extra: dict[str, Any] = {"embedding": {"provider": embedder}} if embedder else {}
    settings = with_offline(cli_settings(config, data_dir, **extra), offline)
    if detach:
        argv = ["serve", *passthrough_flags(config, data_dir, offline)]
        argv += [a for h in homes or [] for a in ("--homes", str(h))]
        argv += ["--port", str(port)] if port else []
        argv += ["--no-watch"] if no_watch else []
        argv += ["--embedder", embedder] if embedder else []
        _serve_detached(settings, argv, port)
    roots = discover_agent_roots(homes, extra_roots=settings.sources.extra_roots)
    try:
        daemon.serve(settings, roots=roots, port=port, watch=not no_watch)
    except daemon.DaemonBusyError:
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
    settings = with_offline(cli_settings(config, data_dir), offline)
    stdio_shim.run_stdio(
        settings,
        autostart=not no_autostart,
        serve_argv=["serve", *passthrough_flags(config, data_dir, offline)],
        v1=not no_v1,
    )


@app.command()
def search(  # noqa: PLR0913  # Typer CLI options
    query: Annotated[str, typer.Argument(help="What to look for (2 to 500 characters).")],
    *,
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
    settings = with_offline(cli_settings(config, data_dir), offline)
    opened = OpenedBackend(settings)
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
    except MemkeepToolError as exc:
        raise fail_exit(exc) from None
    finally:
        opened.close()
    if as_json:
        typer.echo(res.model_dump_json(indent=2))
        return
    typer.echo(f"{res.resolved_repo.name} · {res.mode_used}{' · degraded' if res.degraded else ''}")
    for w in res.warnings:
        typer.echo(f"! {w}")
    for h in res.hits:
        badge = f" [{h.status}]" if h.status else ""
        typer.echo(
            f"{h.rank:>2}. {h.kind}{badge} {h.title or h.id}  ({h.agent}, {h.branch or '?'})"
        )
        typer.echo("    " + " ".join(h.snippet.split())[:SNIPPET_PREVIEW_CHARS])


@app.command()
def handoff(  # noqa: PLR0913  # Typer CLI options
    *,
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
    settings = with_offline(cli_settings(config, data_dir), offline)
    opened = OpenedBackend(settings)
    try:
        req = HandoffInput(
            repo=repo, branch=branch or None, session_id=session_id, max_tokens=max_tokens
        )
        out = opened.backend.handoff(req)
    except MemkeepToolError as exc:
        raise fail_exit(exc) from None
    finally:
        opened.close()
    typer.echo(out.model_dump_json(indent=2) if as_json else (out.markdown or ""))


register_ops_commands(app)
register_eval_commands(app)


def main() -> None:  # pragma: no cover - console entry point
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
