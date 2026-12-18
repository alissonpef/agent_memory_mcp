"""Offline mode: ingest + search + handoff open no non-loopback connection (RNF-10, criterion 8)."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from memkeep import netguard
from memkeep.backend import LocalBackend
from memkeep.config import load_settings
from memkeep.daemon import build_services
from memkeep.embed.fake import HashEmbedder
from memkeep.models.handoff import HandoffInput
from memkeep.models.search import SearchMemoryInput
from memkeep.paths import discover_agent_roots


@pytest.fixture
def guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Outermost socket guard: records (and fails) any non-loopback attempt, even one that
    netguard would have refused, so the test proves nothing even tried to go out."""
    for key in netguard.OFFLINE_ENV:
        monkeypatch.setenv(key, "")  # undo() restores the developer's own values afterwards
    netguard.enable()
    attempts: list[str] = []
    real_connect = socket.socket.connect
    real_create = socket.create_connection
    real_gai = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> Any:
        if self.family in (socket.AF_INET, socket.AF_INET6) and not netguard.is_loopback(
            address[0]
        ):
            attempts.append(f"connect {address[0]}")
        return real_connect(self, address)

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        if not netguard.is_loopback(address[0]):
            attempts.append(f"create_connection {address[0]}")
        return real_create(address, *args, **kwargs)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not netguard.is_loopback(host):
            attempts.append(f"getaddrinfo {host}")
        return real_gai(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    try:
        yield attempts
    finally:
        monkeypatch.undo()
        netguard.disable()


def test_no_non_loopback_connections(
    guard: list[str], synthetic_homes: Path, tmp_path: Path
) -> None:
    settings = load_settings(
        tmp_path / "none.toml",
        {
            "data_dir": str(tmp_path / "data"),
            "embedding": {"provider": "fake"},
            "privacy": {"offline": True},
        },
    )
    svc = build_services(settings, embedder=HashEmbedder(dim=384))  # real ChromaStore on disk
    try:
        assert netguard.enabled()
        stats = svc.pipeline.ingest_all(discover_agent_roots([synthetic_homes]), full=True)
        assert stats.files_error == 0
        assert svc.embed_pending() > 0
        backend = LocalBackend(svc, fallback_cwd="")
        res = backend.search(SearchMemoryInput(query="banco vetorial", repo="acme-billing"))
        assert res.mode_used == "hybrid" and res.hits
        h = backend.handoff(HandoffInput(repo="acme-billing", branch="main"))
        assert h.markdown and h.base_session is not None
        assert backend.status().offline is True
    finally:
        svc.close()
    assert guard == []
    assert netguard.blocked == []


def test_netguard_blocks_remote_and_allows_loopback(guard: list[str]) -> None:
    with pytest.raises(netguard.NetworkBlockedError):
        socket.create_connection(("192.0.2.1", 80), timeout=1)  # TEST-NET-1, never routed
    with pytest.raises(netguard.NetworkBlockedError):
        socket.getaddrinfo("example.com", 443)
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with pytest.raises(netguard.NetworkBlockedError):
        s.connect(("192.0.2.1", 80))
    s.close()
    assert netguard.blocked  # the refusals are recorded
    guard.clear()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        with socket.create_connection(srv.getsockname(), timeout=2):
            pass
    assert guard == []


def test_offline_sets_library_switches(guard: list[str]) -> None:
    import os

    for key, value in netguard.OFFLINE_ENV.items():
        assert os.environ[key] == value


def test_is_loopback() -> None:
    assert (
        netguard.is_loopback("127.0.0.1")
        and netguard.is_loopback("::1")
        and netguard.is_loopback("[::1]")
    )
    assert netguard.is_loopback("localhost") and netguard.is_loopback(b"127.0.0.2")
    assert not netguard.is_loopback("10.0.0.1") and not netguard.is_loopback("example.com")
    assert not netguard.is_loopback(None) and not netguard.is_loopback("")
