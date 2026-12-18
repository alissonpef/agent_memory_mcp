"""The suite itself runs without network (pytest is deterministic: no network, GPU or models)."""

from __future__ import annotations

import socket

import pytest

from conftest import OfflineTestError


def test_suite_refuses_non_loopback_connections() -> None:
    with pytest.raises(OfflineTestError):
        socket.getaddrinfo("huggingface.co", 443)
    with pytest.raises(OfflineTestError):
        socket.create_connection(("203.0.113.7", 443), timeout=0.1)
    with socket.socket() as s, pytest.raises(OfflineTestError):
        s.connect(("203.0.113.7", 443))


def test_suite_allows_loopback() -> None:
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass
