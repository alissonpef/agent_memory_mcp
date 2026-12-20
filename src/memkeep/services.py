"""Service container and file lock shared across CLI, daemon, and backend."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout

from memkeep import netguard
from memkeep.config import Settings
from memkeep.embed.base import (
    Embedder,
    drain_decisions,
    drain_embed_queue,
    embedder_slug,
    make_embedder,
)
from memkeep.ingest.pipeline import IngestOptions, IngestPipeline
from memkeep.llm.gateway import LlmGateway
from memkeep.redact.engine import Redactor
from memkeep.redact.fingerprint import load_or_create_salt
from memkeep.search.rerank import make_reranker
from memkeep.store.db import Database
from memkeep.store.repo import DecisionStore, Store
from memkeep.store.vectors import CHUNKS_PREFIX, ChromaStore, VectorStore, collection_name

DB_FILE = "memkeep.db"
CHROMA_DIR = "chroma"
DRAIN_ROWS = 32  # chunks fetched per embedding round (the encoder batches inside)
LOCK_FILE = "daemon.lock"


class DaemonBusyError(RuntimeError):
    """Another memkeep process holds the index lock."""


class DaemonLock:
    """Non-blocking file lock preventing concurrent index writers in one data_dir."""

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
    """Wires store, redactor, embedder, vector store, pipeline, and LLM gateway."""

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
    # Lazy members are built once even when API, ingest, and embed threads ask together.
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
                self._gateway = LlmGateway(self.settings, self.db)
            return self._gateway

    def make_reranker(self, allow_download: bool = True) -> Any:
        """Configured reranker, or ``None`` when ``search.rerank = "off"``."""
        cfg = self.settings.search
        if cfg.rerank == "off":
            return None
        with self._init_lock:
            if self._reranker is None:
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
                # Lazy import: LangGraph is an optional extra ("llm").
                from memkeep.consolidate.runner import Consolidator  # noqa: PLC0415  # optional [llm] extra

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
                    options=IngestOptions(
                        embed_model=self.embed_slug,
                        on_chunks_removed=self._drop_vectors,
                    ),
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
    """Build a ``Services`` container from ``settings``."""
    if settings.privacy.offline:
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
