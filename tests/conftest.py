"""Shared fixtures. Tests use only the synthetic dataset ``datasets/synthetic/v1``."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from memkeep.daemon import Services
from memkeep.embed.fake import HashEmbedder
from memkeep.eval.datasets import SyntheticDataset, materialize_tree

REPO_ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_V1 = REPO_ROOT / "datasets" / "synthetic" / "v1"

_AGENT_ENV = (
    "CLAUDE_CONFIG_DIR",
    "CODEX_HOME",
    "GEMINI_CLI_HOME",
    "MEMKEEP_CONFIG",
    "MEMKEEP_DATA_DIR",
    "OneDrive",
    "OneDriveConsumer",
    "OneDriveCommercial",
)


class OfflineTestError(ConnectionRefusedError):
    """A test tried to reach a non-loopback host (pytest must run without network)."""


@pytest.fixture(scope="session", autouse=True)
def _no_network() -> Iterator[None]:
    """Refuse every non-loopback connection for the whole run, so an accidental real model
    download or telemetry call fails loudly instead of passing silently on a dev machine.
    Independent of ``memkeep.netguard`` (whose own tests stack on top of this layer)."""
    import socket

    from memkeep.netguard import is_loopback

    real = (socket.socket.connect, socket.socket.connect_ex, socket.create_connection)
    real_gai = socket.getaddrinfo

    def check(host: Any) -> None:
        if not is_loopback(host):
            raise OfflineTestError(f"tests run offline: connection to {host!r} refused")

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            check(address[0])
        return real[0](self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            check(address[0])
        return real[1](self, address)

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        check(address[0])
        return real[2](address, *args, **kwargs)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None:
            check(host)
        return real_gai(host, *args, **kwargs)

    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]
    socket.create_connection = create_connection  # type: ignore[assignment]
    socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.create_connection = real  # type: ignore[method-assign]
        socket.getaddrinfo = real_gai


@pytest.fixture(autouse=True)
def _isolated_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Never touch the developer's real agent homes, config or data dir from a test."""
    for name in _AGENT_ENV:
        monkeypatch.delenv(name, raising=False)
    for name in list(os.environ):
        if name.startswith("MEMKEEP_"):
            monkeypatch.delenv(name, raising=False)
    fake_home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))


@pytest.fixture
def tmp_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("MEMKEEP_DATA_DIR", str(data))
    return data


@pytest.fixture(scope="session")
def synthetic_dataset() -> SyntheticDataset:
    """The committed dataset, read-only, still with ``{{SECRET:...}}`` placeholders."""
    return SyntheticDataset(SYNTHETIC_V1)


@pytest.fixture(scope="session")
def synthetic_dataset_homes(synthetic_dataset: SyntheticDataset) -> Path:
    """``homes/`` of the committed dataset (placeholders, read-only)."""
    return synthetic_dataset.homes


@pytest.fixture(scope="session")
def materialized_dataset(tmp_path_factory: pytest.TempPathFactory) -> SyntheticDataset:
    """A temporary copy of the dataset with the placeholders turned into fake secrets."""
    dst = tmp_path_factory.mktemp("synthetic") / "v1"
    materialize_tree(SYNTHETIC_V1, dst)
    return SyntheticDataset(dst)


@pytest.fixture(scope="session")
def synthetic_homes(materialized_dataset: SyntheticDataset) -> Path:
    """``homes/`` of the materialized copy (one sub-home per agent)."""
    return materialized_dataset.homes


@pytest.fixture
def fake_embedder() -> HashEmbedder:
    return HashEmbedder(dim=384)


@pytest.fixture
def fake_chat_model() -> Iterator[Callable[[list[str | dict[str, Any]]], Any]]:
    """Factory: ``fake_chat_model([...responses])`` returns a scripted LangChain chat model."""
    from memkeep.llm.providers import make_fake_chat_model

    yield make_fake_chat_model


def build_test_services(data_dir: Path, **overrides: Any) -> Services:
    """Services on ``data_dir`` with the deterministic embedder and an in-memory vector store."""
    from memkeep.config import load_settings
    from memkeep.daemon import build_services
    from memkeep.store.vectors import InMemoryVectorStore

    cfg: dict[str, Any] = {"data_dir": str(data_dir), "embedding": {"provider": "fake"}}
    cfg.update(overrides)
    settings = load_settings(data_dir / "no-config.toml", cfg)
    return build_services(settings, embedder=HashEmbedder(dim=384), vectors=InMemoryVectorStore())


@pytest.fixture
def services_factory(tmp_path: Path) -> Iterator[Callable[..., Services]]:
    created: list[Services] = []

    def make(name: str = "data", **overrides: Any) -> Services:
        svc = build_test_services(tmp_path / name, **overrides)
        created.append(svc)
        return svc

    yield make
    for svc in created:
        svc.close()


@pytest.fixture(scope="session")
def ingested(synthetic_homes: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Services]:
    """The materialized synthetic dataset ingested once (full) and embedded with HashEmbedder."""
    from memkeep.paths import discover_agent_roots

    svc = build_test_services(tmp_path_factory.mktemp("ingested") / "data")
    stats = svc.pipeline.ingest_all(discover_agent_roots([synthetic_homes]), full=True)
    assert stats.files_error == 0, stats.errors
    svc.embed_pending()
    yield svc
    svc.close()


def clone_services(src: Services, dst_dir: Path) -> Services:
    """Copy of an ingested data dir (SQLite + salt + in-memory vectors) for tests that write."""
    import shutil

    from memkeep.store.vectors import InMemoryVectorStore

    src.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    dst_dir.mkdir(parents=True)
    for name in ("memkeep.db", "salt"):
        shutil.copyfile(src.data_dir / name, dst_dir / name)
    svc = build_test_services(dst_dir)
    assert isinstance(src.vectors, InMemoryVectorStore)
    svc._vectors = src.vectors.clone()
    return svc


# acme-billing, topic vector-store (golden D-acme-001 → D-acme-003, query Q-0007)
ACME_VECTOR_STORE = (
    (
        "D-acme-001",
        "Usar ChromaDB como banco vetorial",
        "tem filtros por metadados e roda embutido",
        "2026-11-13T17:37:59.000Z",
        [],
    ),
    (
        "D-acme-003",
        "Usar sqlite-vec como banco vetorial",
        "um único arquivo, sem processo extra e backup trivial",
        "2026-11-20T14:03:00.000Z",
        ["D-acme-001"],
    ),
)


def seed_acme_decisions(backend: Any) -> None:
    from memkeep.models.tools import RememberInput

    for did, title, rationale, at, supersedes in ACME_VECTOR_STORE:
        backend.remember(
            RememberInput(
                text=f"{title}: {rationale}",
                repo="acme-billing",
                kind="decision",
                topic="vector-store",
                title=title,
                supersedes=supersedes,
            ),
            decision_id=did,
            at=at,
        )


@pytest.fixture(scope="session")
def seeded(ingested: Services, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Services]:
    """``ingested`` + the acme vector-store decisions created through ``remember``."""
    from memkeep.backend import LocalBackend

    svc = clone_services(ingested, tmp_path_factory.mktemp("seeded") / "data")
    seed_acme_decisions(LocalBackend(svc))
    svc.embed_pending()
    yield svc
    svc.close()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """``windows_only`` tests run only on Windows (the other OSes lack the feature under test)."""
    if os.name == "nt":
        return
    skip = pytest.mark.skip(reason="windows_only")
    for item in items:
        if "windows_only" in item.keywords:
            item.add_marker(skip)


def start_pending_review(svc: Services, title: str = "Usar httpx") -> tuple[str, str]:
    """Run a scripted consolidation over a synthetic acme-billing session until it stops on a
    low-confidence candidate (0.6) waiting for review. Returns ``(session_id, review_id)``."""
    from memkeep.consolidate.runner import Consolidator
    from memkeep.llm.gateway import LlmGateway
    from memkeep.llm.providers import FakeChat

    row = svc.db.query_one(
        "SELECT s.session_id FROM sessions s JOIN repos r ON r.repo_id = s.repo_id "
        "WHERE r.name = 'acme-billing' AND s.parent_session_id IS NULL "
        "AND s.agent = 'claude_code' AND s.active_message_count > 0 ORDER BY s.session_id"
    )
    assert row is not None
    sid = row["session_id"]
    msg = svc.db.query_one(
        "SELECT message_id FROM messages WHERE session_id = ? AND is_active_branch = 1 "
        "AND kind = 'text' AND role = 'user' AND length(text) > 40 ORDER BY ts LIMIT 1",
        (sid,),
    )
    assert msg is not None
    mid = msg["message_id"]
    svc.db.execute(
        "UPDATE messages SET text = text || ' Decidimos usar o cliente httpx.' "
        "WHERE message_id = ?",
        (mid,),
    )

    def respond(schema: Any, system: str, user: str) -> dict[str, Any]:
        """Only the window holding the edited message yields a low-confidence decision."""
        if schema.__name__ == "RelationJudgement":  # unrelated to the seeded decisions
            return {
                "candidate_title": "x",
                "existing_decision_id": None,
                "relation": "unrelated",
                "justification_quote": "",
                "confidence": 0.9,
            }
        if "Decidimos usar o cliente httpx." not in user:
            return {"candidates": []}
        return {
            "candidates": [
                {
                    "topic": "http-client",
                    "title": title,
                    "statement": "O cliente HTTP é o httpx.",
                    "evidence_message_ids": [mid],
                    "evidence_quotes": ["Decidimos usar o cliente httpx."],
                    "confidence": 0.6,
                }
            ]
        }

    svc.settings.llm.provider = "fake"
    cons = Consolidator(
        svc, LlmGateway(svc.settings, svc.db, clients={"fake": FakeChat([respond] * 100)})
    )
    svc._consolidator = cons
    res = cons.run(sid)
    assert res.status == "pending" and len(res.open_reviews) == 1
    return sid, res.open_reviews[0]
