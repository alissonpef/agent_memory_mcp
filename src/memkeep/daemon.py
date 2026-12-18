"""Daemon lifecycle (ADR-0001): one process owns the SQLite index, Chroma, and watcher."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import queue
import threading
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn

from memkeep.backend import LocalBackend
from memkeep.config import Settings
from memkeep.ingest.scanner import Scanner
from memkeep.ingest.watcher import Watcher
from memkeep.logging_setup import configure_logging
from memkeep.models.canonical import Agent
from memkeep.scheduler import Scheduler
from memkeep.services import (
    CHROMA_DIR,
    DB_FILE,
    DRAIN_ROWS,
    LOCK_FILE,
    DaemonBusyError,
    DaemonLock,
    Services,
    build_services,
)
from memkeep.timeutil import to_iso, utcnow
from memkeep.web.app import create_app
from memkeep.web.security import load_or_create_token

__all__ = [
    "CHROMA_DIR",
    "CONTAINER_ENV",
    "DB_FILE",
    "DRAIN_ROWS",
    "LOCK_FILE",
    "STATE_FILE",
    "Daemon",
    "DaemonBusyError",
    "DaemonLock",
    "Services",
    "bind_address",
    "build_services",
    "read_state",
    "serve",
    "write_state",
]

log = logging.getLogger(__name__)

STATE_FILE = "daemon.json"
CONTAINER_ENV = "MEMKEEP_IN_CONTAINER"
EMBED_POLL_INTERVAL_S = 60
THREAD_JOIN_TIMEOUT_S = 10


@dataclass
class _Job:
    job_id: str
    kind: str  # "scan" | "paths"
    full: bool = False
    agent: Any = None
    paths: set[str] = field(default_factory=set)


class Daemon:
    """Workers of ``memkeep serve``: one ingest thread and one embedding thread."""

    def __init__(
        self,
        services: Services,
        roots: Any,
        *,
        watch: bool = True,
        embed: bool = True,
    ) -> None:
        self.services = services
        self.scanner = Scanner(services.pipeline, roots)
        self.watch = watch
        self.poll_interval_s = services.settings.sources.poll_interval_s
        self.debounce_s = services.settings.sources.debounce_s
        self.embed = embed
        self._jobs: queue.Queue[_Job | None] = queue.Queue()
        self._stop = threading.Event()
        self._embed_wake = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._threads: list[threading.Thread] = []
        self._watcher: Any = None
        self._seq = 0
        self.last_stats: Any = None
        self.done_jobs: list[str] = []

    def start(self, *, initial_scan: bool = True) -> None:
        _ = self.services.vectors  # build shared clients before any worker thread runs
        scheduler = Scheduler(self.services)
        self.services.extra["scheduler"] = scheduler
        scheduler.start()
        if initial_scan:
            self.rescan(None, False)
        for name, target in (("ingest", self._ingest_loop), ("poll", self._poll_loop)):
            t = threading.Thread(target=target, name=f"memkeep-{name}", daemon=True)
            t.start()
            self._threads.append(t)
        if self.embed:
            t = threading.Thread(target=self._embed_loop, name="memkeep-embed", daemon=True)
            t.start()
            self._threads.append(t)
        if self.watch:
            self._watcher = Watcher(
                self.scanner.watch_dirs(), self._on_paths, debounce_s=self.debounce_s
            )
            self._watcher.start()

    def stop(self) -> None:
        scheduler = self.services.extra.get("scheduler")
        if scheduler:
            scheduler.stop()
        self._stop.set()
        self._embed_wake.set()
        self._jobs.put(None)
        if self._watcher is not None:
            self._watcher.stop()
        for t in self._threads:
            t.join(timeout=THREAD_JOIN_TIMEOUT_S)

    def _next_id(self) -> str:
        self._seq += 1
        return f"job-{self._seq}"

    def rescan(self, agent: str | None, full: bool) -> str:
        job = _Job(self._next_id(), "scan", full=full, agent=Agent(agent) if agent else None)
        self._idle.clear()
        self._jobs.put(job)
        return job.job_id

    def _on_paths(self, paths: set[str]) -> None:
        self._idle.clear()
        self._jobs.put(_Job(self._next_id(), "paths", paths=paths))

    def wait_idle(self, timeout_s: float = 30.0) -> bool:
        """Block until the ingest queue is drained."""
        return self._idle.wait(timeout_s)

    def _ingest_loop(self) -> None:
        while not self._stop.is_set():
            job = self._jobs.get()
            if job is None:
                return
            try:
                if job.kind == "scan":
                    self.last_stats = self.scanner.scan(full=job.full, agent=job.agent)
                else:
                    self.last_stats = self.scanner.scan_paths(job.paths)
            except Exception as exc:  # noqa: BLE001  # daemon loop must survive single-round errors
                log.warning("ingest job failed: %s", type(exc).__name__)
            self.done_jobs.append(job.job_id)
            self._embed_wake.set()
            if self._jobs.empty():
                self._idle.set()

    def _poll_loop(self) -> None:
        while not self._stop.wait(self.poll_interval_s):
            if self._jobs.empty():
                self.rescan(None, False)

    def _embed_loop(self) -> None:
        while not self._stop.is_set():
            self._embed_wake.wait(timeout=EMBED_POLL_INTERVAL_S)
            self._embed_wake.clear()
            if self._stop.is_set():
                return
            try:
                while not self._stop.is_set() and self.services.embed_pending(max_batches=4):
                    pass
            except Exception as exc:  # noqa: BLE001  # fallback to lexical-only when embedder fails
                log.warning("embedding round failed: %s", type(exc).__name__)


def write_state(data_dir: Path, *, port: int, host: str) -> None:
    state = {"pid": os.getpid(), "host": host, "port": port, "started_at": to_iso(utcnow())}
    (data_dir / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")


def read_state(data_dir: Path) -> dict[str, Any] | None:
    path = data_dir / STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def bind_address(host: str, environ: Mapping[str, str] | None = None) -> str:
    """Address uvicorn listens on: loopback only, except inside a container."""
    env = os.environ if environ is None else environ
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("memkeep only binds to loopback (RNF-16)")
    return "0.0.0.0" if env.get(CONTAINER_ENV) == "1" else host  # noqa: S104  # container bind only; compose maps 127.0.0.1


def serve(
    settings: Settings,
    *,
    roots: Any,
    port: int | None = None,
    watch: bool = True,
) -> None:
    """Run the daemon in the foreground until interrupted (``memkeep serve``)."""
    configure_logging(settings.log.level, json_format=settings.log.json_format)
    host = settings.server.host
    bind = bind_address(host)
    bound_port = port or settings.server.port
    lock = DaemonLock(settings.resolved_data_dir)
    lock.acquire()
    try:
        services = build_services(settings)
        daemon = Daemon(services, roots, watch=watch)
        token = load_or_create_token(services.data_dir)

        @contextlib.asynccontextmanager
        async def workers() -> AsyncIterator[None]:
            daemon.start()
            write_state(services.data_dir, port=bound_port, host=host)
            try:
                yield
            finally:
                daemon.stop()
                (services.data_dir / STATE_FILE).unlink(missing_ok=True)

        app = create_app(
            LocalBackend(services, fallback_cwd=""),
            token=token,
            port=bound_port,
            rescan=daemon.rescan,
            lifespan_hooks=[workers],
        )
        uvicorn.run(app, host=bind, port=bound_port, log_level="warning", access_log=False)
        services.close()
    finally:
        lock.release()
