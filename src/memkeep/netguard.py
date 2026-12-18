"""``--offline``: refuse every non-loopback network connection in this process (RF-18, RNF-10).

``enable()`` patches ``socket.socket.connect``/``connect_ex``, ``socket.create_connection`` and
``socket.getaddrinfo`` (so DNS for a remote name fails before any packet leaves), and sets the
offline switches of the ML libraries (Hugging Face Hub, transformers, Chroma telemetry).
Loopback stays open: the daemon API, the stdio shim and a local Ollama keep working.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import threading
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

OFFLINE_ENV = {
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "ANONYMIZED_TELEMETRY": "False",
    "DO_NOT_TRACK": "1",
}
LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}


class NetworkBlockedError(ConnectionRefusedError):
    """Raised instead of opening a non-loopback connection while offline."""


_lock = threading.Lock()
_originals: dict[str, Any] = {}
blocked: list[str] = []  # destinations refused since enable(); for tests and `doctor`


def is_loopback(host: object) -> bool:
    if host is None:
        return False
    name = host.decode() if isinstance(host, bytes) else str(host)
    name = name.strip("[]").split("%", 1)[0].lower()
    if name in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _check(address: object) -> None:
    if isinstance(address, tuple) and address:
        host = address[0]
    elif isinstance(address, (str, bytes)):  # AF_UNIX path: local by definition
        return
    else:
        host = address
    if not is_loopback(host):
        blocked.append(str(host))
        log.warning("offline: blocked connection to non-loopback host")
        raise NetworkBlockedError(f"memkeep offline mode: connection to {host!r} blocked")


def enabled() -> bool:
    return bool(_originals)


def enable() -> None:
    with _lock:
        os.environ.update(OFFLINE_ENV)
        if _originals:
            return
        _originals.update(
            connect=socket.socket.connect,
            connect_ex=socket.socket.connect_ex,
            create_connection=socket.create_connection,
            getaddrinfo=socket.getaddrinfo,
        )
        orig_connect: Callable[..., Any] = _originals["connect"]
        orig_connect_ex: Callable[..., Any] = _originals["connect_ex"]
        orig_create: Callable[..., Any] = _originals["create_connection"]
        orig_gai: Callable[..., Any] = _originals["getaddrinfo"]

        def connect(self: socket.socket, address: Any) -> Any:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                _check(address)
            return orig_connect(self, address)

        def connect_ex(self: socket.socket, address: Any) -> Any:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                _check(address)
            return orig_connect_ex(self, address)

        def create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
            _check(address)
            return orig_create(address, *args, **kwargs)

        def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
            if host is not None:
                _check((host,))
            return orig_gai(host, *args, **kwargs)

        socket.socket.connect = connect  # type: ignore[method-assign,assignment]
        socket.socket.connect_ex = connect_ex  # type: ignore[method-assign,assignment]
        socket.create_connection = create_connection
        socket.getaddrinfo = getaddrinfo


def disable() -> None:
    """Undo ``enable`` (tests only; the CLI never turns offline mode off in-process)."""
    with _lock:
        if not _originals:
            return
        socket.socket.connect = _originals["connect"]  # type: ignore[method-assign]
        socket.socket.connect_ex = _originals["connect_ex"]  # type: ignore[method-assign]
        socket.create_connection = _originals["create_connection"]
        socket.getaddrinfo = _originals["getaddrinfo"]
        _originals.clear()
        blocked.clear()
