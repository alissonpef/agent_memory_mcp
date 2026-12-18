"""Daemon lifecycle (ADR-001): one process owns the SQLite index, Chroma and the watcher.

``Services`` wires the store, redactor, embedder, vector store and ingest pipeline from settings.
``DaemonLock`` is a non-blocking file lock in the data dir: the CLI write commands and the daemon
take it, so two writers never touch the index at the same time.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from memkeep.config import Settings
from memkeep.embed.base import (
    Embedder,
    drain_decisions,
    drain_embed_queue,
    embedder_slug,
    make_embedder,
)
from memkeep.ingest.pipeline import IngestPipeline
from memkeep.redact.engine import Redactor
from memkeep.redact.fingerprint import load_or_create_salt
from memkeep.store.db import Database
from memkeep.store.repo import DecisionStore, Store
from memkeep.store.vectors import CHUNKS_PREFIX, ChromaStore, VectorStore, collection_name

log = logging.getLogger(__name__)

DB_FILE = "memkeep.db"
CHROMA_DIR = "chroma"
DRAIN_ROWS = 32  # chunks fetched per embedding round (the encoder batches inside, D-030)
LOCK_FILE = "daemon.lock"


class DaemonBusyError(RuntimeError):
    """Another memkeep process holds the index lock."""


class DaemonLock:
    def __init__(self, data_dir: Path) -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = FileLock(str(data_dir / LOCK_FILE))

    def acquire(self) -> None:
        try:
            self._lock.acquire(timeout=0)
        except Timeout as exc:
            raise DaemonBusyError("another memkeep process owns this data dir") from exc

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> DaemonLock:
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


@dataclass
class Services:
    settings: Settings
    data_dir: Path
    db: Database
    store: Store
    redactor: Redactor
    _embedder: Embedder | None = None
    _vectors: VectorStore | None = None
    _pipeline: IngestPipeline | None = None
    _consolidator: Any = None
    _reranker: Any = None
    _gateway: Any = None
    extra: dict[str, Any] = field(default_factory=dict)
    # Lazy members are built once even when the API, ingest and embed threads ask together:
    # two concurrent chromadb.PersistentClient() on one path fail (D-028).
    _init_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @property
    def decisions(self) -> DecisionStore:
        return DecisionStore(self.db)

    @property
    def embedder(self) -> Embedder:
        with self._init_lock:
            if self._embedder is None:
                e = self.settings.embedding
                self._embedder = make_embedder(
                    e.provider,
                    e.model,
                    device=e.device,
                    batch_size=e.batch_size,
                    ollama_base_url=self.settings.llm.ollama_base_url,
                )
            return self._embedder

    @property
    def vectors(self) -> VectorStore:
        with self._init_lock:
            if self._vectors is None:
                self._vectors = ChromaStore(self.data_dir / CHROMA_DIR)
            return self._vectors

    @property
    def embed_slug(self) -> str:
        """Slug of the configured embedder, without loading its model."""
        if self._embedder is not None:
            return self._embedder.model_slug
        e = self.settings.embedding
        return embedder_slug(e.provider, e.model)

    @property
    def gateway(self) -> Any:
        """The audited LLM gateway shared by consolidation and the handoff summary."""
        with self._init_lock:
            if self._gateway is None:
                from memkeep.llm.gateway import LlmGateway

                self._gateway = LlmGateway(self.settings, self.db)
            return self._gateway

    def make_reranker(self, allow_download: bool = True) -> Any:
        """The configured reranker, or ``None`` when ``search.rerank = "off"``. Loaded lazily by
        the search service; ``embedding.provider = "fake"`` selects the offline fake."""
        cfg = self.settings.search
        if cfg.rerank == "off":
            return None
        with self._init_lock:
            if self._reranker is None:
                from memkeep.search.rerank import make_reranker

                self._reranker = make_reranker(
                    cfg.rerank_model,
                    provider=self.settings.embedding.provider,
                    device=self.settings.embedding.device,
                    allow_download=allow_download,
                )
            return self._reranker

    @property
    def consolidator(self) -> Any:
        """The decision consolidator (LangGraph + audited LLM gateway), built on first use."""
        with self._init_lock:
            if self._consolidator is None:
                from memkeep.consolidate.runner import Consolidator

                self._consolidator = Consolidator(self, self.gateway)
            return self._consolidator

    @property
    def chunk_collection(self) -> str:
        return collection_name(CHUNKS_PREFIX, self.embed_slug)

    @property
    def pipeline(self) -> IngestPipeline:
        with self._init_lock:
            if self._pipeline is None:
                self._pipeline = IngestPipeline(
                    self.store,
                    self.settings,
                    self.redactor,
                    embed_model=self.embed_slug,
                    on_chunks_removed=self._drop_vectors,
                )
            return self._pipeline

    def _drop_vectors(self, chunk_ids: list[str]) -> None:
        self.vectors.delete(self.chunk_collection, chunk_ids)

    def embed_pending(self, max_batches: int | None = None) -> int:
        n = drain_embed_queue(
            self.store,
            self.vectors,
            self.embedder,
            batch_size=DRAIN_ROWS,
            max_batches=max_batches,
        )
        return n + drain_decisions(self.store, self.vectors, self.embedder, batch_size=DRAIN_ROWS)

    def close(self) -> None:
        if self._consolidator is not None:
            self._consolidator.close()
        self.db.close()


def build_services(
    settings: Settings,
    *,
    embedder: Embedder | None = None,
    vectors: VectorStore | None = None,
    read_only: bool = False,
) -> Services:
    if settings.privacy.offline:
        from memkeep import netguard

        netguard.enable()
    data_dir = settings.resolved_data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(data_dir / DB_FILE, read_only=read_only)
    salt = load_or_create_salt(data_dir)
    return Services(
        settings=settings,
        data_dir=data_dir,
        db=db,
        store=Store(db),
        redactor=Redactor(salt=salt),
        _embedder=embedder,
        _vectors=vectors,
    )


# ---------------------------------------------------------------------------------- runtime
STATE_FILE = "daemon.json"


@dataclass
class _Job:
    job_id: str
    kind: str  # "scan" | "paths"
    full: bool = False
    agent: Any = None
    paths: set[str] = field(default_factory=set)


class Daemon:
    """Workers of ``memkeep serve``: one ingest thread fed by a job queue (startup scan, watcher
    events, periodic poll, ``/api/ingest/rescan``) and one embedding thread. The ingest thread
    is the only one that parses files; API writes (``remember``/``forget``) share the same
    ``Database`` lock, so every transaction is serialized."""

    def __init__(
        self,
        services: Services,
        roots: Any,
        *,
        watch: bool = True,
        poll_interval_s: float | None = None,
        debounce_s: float | None = None,
        embed: bool = True,
    ) -> None:
        import queue
        import threading

        from memkeep.ingest.scanner import Scanner

        self.services = services
        self.scanner = Scanner(services.pipeline, roots)
        self.watch = watch
        self.poll_interval_s = poll_interval_s or services.settings.sources.poll_interval_s
        self.debounce_s = services.settings.sources.debounce_s if debounce_s is None else debounce_s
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

    # ------------------------------------------------------------------ lifecycle
    def start(self, *, initial_scan: bool = True) -> None:
        import threading

        from memkeep.ingest.watcher import Watcher
        from memkeep.scheduler import Scheduler

        _ = self.services.vectors  # build the shared clients before any worker thread runs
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
            t.join(timeout=10)

    # ------------------------------------------------------------------ jobs
    def _next_id(self) -> str:
        self._seq += 1
        return f"job-{self._seq}"

    def rescan(self, agent: str | None, full: bool) -> str:
        from memkeep.models.canonical import Agent

        job = _Job(self._next_id(), "scan", full=full, agent=Agent(agent) if agent else None)
        self._idle.clear()
        self._jobs.put(job)
        return job.job_id

    def _on_paths(self, paths: set[str]) -> None:
        self._idle.clear()
        self._jobs.put(_Job(self._next_id(), "paths", paths=paths))

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Tests/CLI: block until the queue is drained."""
        return self._idle.wait(timeout)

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
            except Exception as exc:  # the daemon survives any bad round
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
            self._embed_wake.wait(timeout=60)
            self._embed_wake.clear()
            if self._stop.is_set():
                return
            try:
                while not self._stop.is_set() and self.services.embed_pending(max_batches=4):
                    pass
            except Exception as exc:  # model missing, Ollama down…: search stays lexical-complete
                log.warning("embedding round failed: %s", type(exc).__name__)


def write_state(data_dir: Path, *, port: int, host: str) -> None:
    import json
    import os

    from memkeep.timeutil import to_iso, utcnow

    state = {"pid": os.getpid(), "host": host, "port": port, "started_at": to_iso(utcnow())}
    (data_dir / STATE_FILE).write_text(json.dumps(state), encoding="utf-8")


def read_state(data_dir: Path) -> dict[str, Any] | None:
    import json

    path = data_dir / STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


CONTAINER_ENV = "MEMKEEP_IN_CONTAINER"


def bind_address(host: str, environ: Mapping[str, str] | None = None) -> str:
    """Address uvicorn listens on. Loopback only (RNF-16), except inside a container.

    A container's loopback is unreachable through a published port, so the image sets
    ``MEMKEEP_IN_CONTAINER=1`` and listens on all interfaces *of the container*; the compose file
    publishes the port on the host's 127.0.0.1 only. Token, Host and Origin checks still apply.
    """
    env = os.environ if environ is None else environ
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("memkeep only binds to loopback (RNF-16)")
    return "0.0.0.0" if env.get(CONTAINER_ENV) == "1" else host


def serve(
    settings: Settings,
    *,
    roots: Any,
    port: int | None = None,
    watch: bool = True,
    embedder: Embedder | None = None,
    vectors: VectorStore | None = None,
) -> None:
    """Run the daemon in the foreground until interrupted (``memkeep serve``)."""
    import contextlib
    from collections.abc import AsyncIterator

    import uvicorn

    from memkeep.backend import LocalBackend
    from memkeep.logging_setup import configure_logging
    from memkeep.web.app import create_app
    from memkeep.web.security import load_or_create_token

    configure_logging(settings.log.level, json_format=settings.log.json_format)
    host = settings.server.host
    bind = bind_address(host)
    port = port or settings.server.port
    lock = DaemonLock(settings.resolved_data_dir)
    lock.acquire()
    try:
        services = build_services(settings, embedder=embedder, vectors=vectors)
        daemon = Daemon(services, roots, watch=watch)
        token = load_or_create_token(services.data_dir)

        @contextlib.asynccontextmanager
        async def workers() -> AsyncIterator[None]:
            daemon.start()
            write_state(services.data_dir, port=port, host=host)
            try:
                yield
            finally:
                daemon.stop()
                (services.data_dir / STATE_FILE).unlink(missing_ok=True)

        app = create_app(
            LocalBackend(services, fallback_cwd=""),
            token=token,
            port=port,
            rescan=daemon.rescan,
            lifespan_hooks=[workers],
        )
        uvicorn.run(app, host=bind, port=port, log_level="warning", access_log=False)
        services.close()
    finally:
        lock.release()
