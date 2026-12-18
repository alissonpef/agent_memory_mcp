"""Shared CLI helpers and maintenance/operation subcommands (forget, export, backup, stop, ui)."""

from __future__ import annotations

import json
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

import psutil
import typer

from memkeep import netguard
from memkeep.backend import LocalBackend
from memkeep.config import Settings, load_settings
from memkeep.daemon import (
    DB_FILE,
    STATE_FILE,
    DaemonBusyError,
    DaemonLock,
    build_services,
    read_state,
)
from memkeep.eval.corpus import seed_golden_decisions
from memkeep.mcp_server.stdio_shim import HttpBackend, daemon_url, degraded_backend
from memkeep.models.tools import MemkeepToolError
from memkeep.paths import discover_agent_roots
from memkeep.portability import ExportError, backup_database, export_repo
from memkeep.web.security import read_token

ConfigOpt = Annotated[Path | None, typer.Option("--config", help="Path to a config TOML file.")]
DataDirOpt = Annotated[Path | None, typer.Option("--data-dir", help="memkeep data directory.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]
HomesOpt = Annotated[
    list[Path] | None, typer.Option("--homes", help="Scan these home dirs instead of ~.")
]
EmbedderOpt = Annotated[
    str | None,
    typer.Option("--embedder", help="Embedding provider: sentence_transformers | ollama | fake."),
]
OfflineOpt = Annotated[
    bool, typer.Option("--offline", help="Block every non-loopback connection (netguard).")
]

HTTP_ERROR_STATUS = 400
STOP_TIMEOUT_S = 15


def cli_settings(config: Path | None, data_dir: Path | None, **extra: Any) -> Settings:
    overrides: dict[str, Any] = {k: v for k, v in extra.items() if v is not None}
    if data_dir is not None:
        overrides["data_dir"] = data_dir
    return load_settings(config, overrides)


def with_offline(settings: Settings, offline: bool) -> Settings:
    if offline:
        settings.privacy.offline = True
    if settings.privacy.offline:
        netguard.enable()
    return settings


def passthrough_flags(config: Path | None, data_dir: Path | None, offline: bool) -> list[str]:
    argv: list[str] = []
    if config is not None:
        argv += ["--config", str(config)]
    if data_dir is not None:
        argv += ["--data-dir", str(data_dir)]
    if offline:
        argv.append("--offline")
    return argv


def echo_json(payload: Any) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def fail_exit(exc: Exception) -> typer.Exit:
    if isinstance(exc, MemkeepToolError):
        typer.echo(f"error: {exc.code}: {exc.message}", err=True)
        for c in exc.candidates:
            typer.echo(f"  - {c}", err=True)
        return typer.Exit(2)
    raise exc


class OpenedBackend:
    """Backend for one CLI command: daemon HTTP, in-process under lock, or degraded read-only."""

    def __init__(self, settings: Settings) -> None:
        cwd = str(Path.cwd())
        self.lock: DaemonLock | None = None
        self.services: Any = None
        self.remote = False
        http = HttpBackend(daemon_url(settings), read_token(settings.resolved_data_dir), cwd=cwd)
        if http.ping():
            self.backend: Any = http
            self.remote = True
            return
        http.close()
        lock = DaemonLock(settings.resolved_data_dir)
        try:
            lock.acquire()
        except DaemonBusyError:
            self.backend = degraded_backend(settings, cwd)
            return
        self.lock = lock
        self.services = build_services(settings)
        self.backend = LocalBackend(self.services, fallback_cwd=cwd)

    def close(self) -> None:
        if self.services is not None:
            self.services.close()
        if self.lock is not None:
            self.lock.release()


def _forget_cmd(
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
    opened = OpenedBackend(cli_settings(config, data_dir))
    try:
        stats = _run_forget(opened, session_id=session_id, repo=repo)
    except typer.Exit:
        raise
    except MemkeepToolError as exc:
        raise fail_exit(exc) from None
    finally:
        opened.close()
    echo_json(stats)


def _run_forget(opened: OpenedBackend, *, session_id: str | None, repo: str | None) -> Any:
    if opened.remote:
        if repo:
            typer.echo("error: stop the daemon to forget a whole repository", err=True)
            raise typer.Exit(2)
        resp = opened.backend.client.delete(f"/api/sessions/{session_id}")
        if resp.status_code >= HTTP_ERROR_STATUS:
            typer.echo(f"error: {resp.json().get('code', resp.status_code)}", err=True)
            raise typer.Exit(2)
        return resp.json()
    if opened.services is None:
        typer.echo("error: the index is locked by a daemon that does not answer", err=True)
        raise typer.Exit(2)
    return opened.backend.forget(session_id=session_id, repo=repo)


def _export_cmd(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    repo: Annotated[str, typer.Option("--repo", help="Repository id or name.")] = "",
    fmt: Annotated[str, typer.Option("--format", help="Only 'jsonl' is supported.")] = "jsonl",
    out: Annotated[Path | None, typer.Option("--out", help="Destination file.")] = None,
) -> None:
    """Export one repository (sessions, messages, decisions) as JSON Lines."""
    if fmt != "jsonl" or not repo:
        typer.echo("error: use --repo <id|name> and --format jsonl", err=True)
        raise typer.Exit(2)
    settings = cli_settings(config, data_dir)
    target = out or Path(f"memkeep-export-{repo}.jsonl")
    try:
        counts = export_repo(settings.resolved_data_dir / DB_FILE, repo, target)
    except ExportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    echo_json({"out": str(target), **counts})


def _backup_cmd(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    out: Annotated[Path | None, typer.Option("--out", help="Destination .db file.")] = None,
) -> None:
    """Snapshot the SQLite store with VACUUM INTO (vector/BM25 indexes are rebuilt on demand)."""
    settings = cli_settings(config, data_dir)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = out or (settings.resolved_data_dir / "backups" / f"memkeep-{stamp}.db")
    try:
        done = backup_database(settings.resolved_data_dir / DB_FILE, target)
    except ExportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    echo_json({"backup": str(done), "bytes": done.stat().st_size})


def _seed_demo_cmd(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    dataset: Annotated[Path, typer.Option("--dataset", help="Synthetic dataset directory.")] = Path(
        "datasets/synthetic/v1"
    ),
    embedder: EmbedderOpt = "fake",
) -> None:
    """Ingest the synthetic dataset and load its golden decisions (demo stack, idempotent)."""
    golden_file = dataset / "golden_decisions.jsonl"
    if not (dataset / "homes").is_dir() or not golden_file.is_file():
        typer.echo(f"error: {dataset} is not a synthetic dataset", err=True)
        raise typer.Exit(2)
    golden = [
        json.loads(line) for line in golden_file.read_text(encoding="utf-8").splitlines() if line
    ]
    settings = cli_settings(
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
    echo_json({"decisions_seeded": seeded, "chunks_embedded": embedded})


def _stop_cmd(config: ConfigOpt = None, data_dir: DataDirOpt = None) -> None:
    """Stop the daemon that owns this data dir (only a process whose command line is memkeep's)."""
    settings = cli_settings(config, data_dir)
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
        proc.wait(timeout=STOP_TIMEOUT_S)
    except psutil.TimeoutExpired:
        proc.kill()
    typer.echo("daemon stopped")


def _ui_cmd(
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    no_browser: Annotated[bool, typer.Option("--no-browser", help="Only print the URL.")] = False,
) -> None:
    """Open the web UI (logs the browser in with the local token)."""
    settings = cli_settings(config, data_dir)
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


def _consolidate_cmd(  # noqa: PLR0913  # Typer CLI options
    *,
    config: ConfigOpt = None,
    data_dir: DataDirOpt = None,
    repo: Annotated[str | None, typer.Option("--repo", help="repo_id, name or path.")] = None,
    session: Annotated[str | None, typer.Option("--session", help="One session id.")] = None,
    limit: Annotated[int | None, typer.Option("--limit", min=1)] = None,
    as_json: JsonOpt = False,
) -> None:
    """Extract and supersede technical decisions from indexed sessions (local LLM by default)."""
    opened = OpenedBackend(cli_settings(config, data_dir))
    try:
        out = (
            opened.backend.consolidate_async(repo, session, limit)
            if opened.remote
            else opened.backend.consolidate(repo, session, limit)
        )
    except MemkeepToolError as exc:
        raise fail_exit(exc) from None
    finally:
        opened.close()
    if as_json:
        echo_json(out.model_dump(mode="json"))
        return
    if out.queued:
        typer.echo(f"queued {len(out.queued)} sessions in the daemon")
    for r in out.results:
        typer.echo(f"{r['session_id']}: {r['status']} {r.get('stats') or ''}")
    if not out.queued and not out.results:
        typer.echo("nothing to consolidate")


def register_ops_commands(app: typer.Typer) -> None:
    app.command("forget")(_forget_cmd)
    app.command("export")(_export_cmd)
    app.command("backup")(_backup_cmd)
    app.command("seed-demo")(_seed_demo_cmd)
    app.command("stop")(_stop_cmd)
    app.command("ui")(_ui_cmd)
    app.command("consolidate")(_consolidate_cmd)
