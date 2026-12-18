"""Embedder protocol shared by the local models and the deterministic test embedder."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from memkeep.store.repo import Store
    from memkeep.store.vectors import VectorStore

from memkeep.store.db import RowLike

log = logging.getLogger(__name__)


@runtime_checkable
class Embedder(Protocol):
    """Turns text into L2-normalized vectors.

    ``model_slug`` names the Chroma collection (``chunks__{model_slug}__v1``), so two embedders
    with different vector spaces never share a collection.
    """

    model_slug: str
    dim: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def chunk_metadata(row: RowLike) -> dict[str, str | int | float | bool]:
    """Chroma metadata of a chunk (PRD 5.10); ``row`` joins ``chunks`` with ``sessions``."""
    from memkeep.timeutil import epoch_s, parse_ts

    ts = parse_ts(row["ts_end"])
    return {
        "session_id": row["session_id"],
        "agent": row["agent"],
        "repo_id": row["repo_id"] or "",
        "branch": row["branch"] or "",
        "branch_source": row["branch_source"] or "unknown",
        "ts_end": epoch_s(ts) if ts else 0,
        "is_active": bool(row["is_active"]),
        "is_sidechain": bool(row["is_sidechain"]),
    }


def drain_embed_queue(
    store: Store,
    vectors: VectorStore,
    embedder: Embedder,
    *,
    batch_size: int = 32,
    max_batches: int | None = None,
) -> int:
    """Embed queued chunks of ``embedder``'s model into ``chunks__{slug}__v1``. Returns count."""
    from memkeep.models.guards import RedactedText, require_redacted
    from memkeep.store.vectors import CHUNKS_PREFIX, collection_name

    col = collection_name(CHUNKS_PREFIX, embedder.model_slug)
    done = 0
    batches = 0
    while max_batches is None or batches < max_batches:
        rows = store.db.query(
            """SELECT c.chunk_rowid, c.chunk_id, c.session_id, c.agent, c.repo_id, c.branch,
                      c.ts_end, c.is_active, c.is_sidechain, c.title, c.text, s.branch_source
               FROM embed_queue q JOIN chunks c ON c.chunk_rowid = q.chunk_rowid
               JOIN sessions s ON s.session_id = c.session_id
               WHERE q.model = ? AND q.attempts < 5 ORDER BY q.chunk_rowid LIMIT ?""",
            (embedder.model_slug, batch_size),
        )
        if not rows:
            break
        batches += 1
        # stored chunk text is built only from redacted messages
        texts = [
            require_redacted(RedactedText.trusted(f"{r['title'] or ''}\n{r['text']}")) for r in rows
        ]
        try:
            vecs = embedder.embed_documents([str(t) for t in texts])
        except Exception:
            store.db.executemany(
                "UPDATE embed_queue SET attempts = attempts + 1 WHERE chunk_rowid = ?",
                [(r["chunk_rowid"],) for r in rows],
            )
            log.warning("embedding batch failed (%d chunks)", len(rows))
            continue
        active = [(r, v) for r, v in zip(rows, vecs, strict=True) if r["is_active"]]
        vectors.upsert(
            col,
            [r["chunk_id"] for r, _ in active],
            [v for _, v in active],
            [chunk_metadata(r) for r, _ in active],
        )
        with store.db.tx():
            store.db.executemany(
                "UPDATE chunks SET embedded_model = ? WHERE chunk_rowid = ?",
                [(embedder.model_slug, r["chunk_rowid"]) for r, _ in active],
            )
            store.db.executemany(
                "DELETE FROM embed_queue WHERE chunk_rowid = ?", [(r["chunk_rowid"],) for r in rows]
            )
        done += len(active)
    return done


def decision_metadata(row: RowLike) -> dict[str, str | int | float | bool]:
    from memkeep.timeutil import epoch_s, parse_ts

    ts = parse_ts(row["valid_from"])
    return {
        "repo_id": row["repo_id"],
        "branch": row["branch"] or "",
        "topic": row["topic"],
        "status": row["status"],
        "valid_from": epoch_s(ts) if ts else 0,
    }


def drain_decisions(
    store: Store, vectors: VectorStore, embedder: Embedder, *, batch_size: int = 32
) -> int:
    """(Re-)embed decisions whose ``embedded_model`` is NULL (new or status changed)."""
    from memkeep.models.guards import RedactedText, require_redacted
    from memkeep.store.vectors import DECISIONS_PREFIX, collection_name

    col = collection_name(DECISIONS_PREFIX, embedder.model_slug)
    done = 0
    while True:
        rows = store.db.query(
            "SELECT * FROM decisions WHERE embedded_model IS NULL OR embedded_model != ? "
            "ORDER BY decision_rowid LIMIT ?",
            (embedder.model_slug, batch_size),
        )
        if not rows:
            return done
        texts = [
            str(
                require_redacted(
                    RedactedText.trusted(f"{r['title']}\n{r['statement']}\n{r['rationale'] or ''}")
                )
            )
            for r in rows
        ]
        vecs = embedder.embed_documents(texts)
        vectors.upsert(
            col, [r["decision_id"] for r in rows], vecs, [decision_metadata(r) for r in rows]
        )
        store.db.executemany(
            "UPDATE decisions SET embedded_model = ? WHERE decision_id = ?",
            [(embedder.model_slug, r["decision_id"]) for r in rows],
        )
        done += len(rows)


def embedder_slug(provider: str, model: str) -> str:
    """The ``model_slug`` that ``make_embedder(provider, model)`` would have, without loading
    the model (ingestion only needs the slug to queue chunks; D-030)."""
    if provider == "fake":
        from memkeep.embed.fake import hash_slug

        return hash_slug()
    if provider == "ollama":
        from memkeep.embed.ollama_embedder import ollama_slug

        return ollama_slug(model)
    from memkeep.embed.st_embedder import model_slug

    return model_slug(model)


def make_embedder(
    provider: str,
    model: str,
    *,
    device: str = "auto",
    batch_size: int = 8,
    ollama_base_url: str = "http://127.0.0.1:11434",
) -> Embedder:
    if provider == "fake":
        from memkeep.embed.fake import HashEmbedder

        return HashEmbedder()
    if provider == "ollama":
        from memkeep.embed.ollama_embedder import OllamaEmbedder

        return OllamaEmbedder(model, base_url=ollama_base_url)
    from memkeep.embed.st_embedder import SentenceTransformerEmbedder

    return SentenceTransformerEmbedder(model, device=device, batch_size=batch_size)
