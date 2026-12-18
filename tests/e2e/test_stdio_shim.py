"""``memkeep mcp`` as a real subprocess over stdio via the SDK client (PRD 7.1, criterion 6)."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import anyio
import httpx
import pytest
from mcp.client.stdio import StdioServerParameters

from conftest import clone_services
from mcp import Client
from memkeep.daemon import STATE_FILE, Services
from memkeep.mcp_server.tools import parse_tool_error

pytestmark = pytest.mark.slow


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _shim(data_dir: Path, *extra: str) -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "memkeep", "mcp", "--data-dir", str(data_dir), *extra],
        env=_env(),
    )


@pytest.fixture
def daemon(synthetic_homes: Path, tmp_path: Path) -> Iterator[tuple[Path, int]]:
    data_dir, port = tmp_path / "data", _free_port()
    log = (tmp_path / "daemon.log").open("wb")
    proc = subprocess.Popen(  # noqa: S603  # fixed test python -m memkeep command
        [
            sys.executable,
            "-m",
            "memkeep",
            "serve",
            "--data-dir",
            str(data_dir),
            "--homes",
            str(synthetic_homes),
            "--port",
            str(port),
            "--no-watch",
            "--embedder",
            "fake",
        ],
        stdout=log,
        stderr=log,
        env=_env(),
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert proc.poll() is None, (tmp_path / "daemon.log").read_text(errors="replace")
            time.sleep(0.25)
        else:
            pytest.fail("daemon did not start")
        yield data_dir, port
    finally:
        proc.terminate()
        proc.wait(timeout=20)
        log.close()


def test_stdio_roundtrip(daemon: tuple[Path, int]) -> None:
    data_dir, _ = daemon

    async def main() -> None:
        async with Client(_shim(data_dir, "--no-autostart")) as client:
            assert {t.name for t in (await client.list_tools()).tools} >= {
                "memory_status",
                "get_handoff",
            }
            res = await client.call_tool("memory_status", {})
            assert res.is_error is False
            assert res.structured_content["daemon"] == "up"
            deadline = time.monotonic() + 60  # the daemon ingests in the background after start
            while res.structured_content["sessions_main"] < 150 and time.monotonic() < deadline:
                await anyio.sleep(0.5)
                res = await client.call_tool("memory_status", {})
            assert res.structured_content["sessions_main"] == 150
            hits = await client.call_tool(
                "search_memory", {"query": "paginação de faturas", "repo": "acme-billing"}
            )
            assert hits.is_error is False, hits.content
            assert hits.structured_content["degraded"] is False
            note = await client.call_tool(
                "remember", {"text": "Nota de teste e2e", "repo": "acme-billing"}
            )
            assert note.is_error is False and note.structured_content["status"] == "stored"

    anyio.run(main)


@pytest.fixture
def offline_index(seeded: Services, tmp_path: Path) -> Path:
    svc = clone_services(seeded, tmp_path / "data")
    svc.close()
    return tmp_path / "data"


def test_stdio_degraded_mode(offline_index: Path) -> None:
    async def main() -> None:
        async with Client(_shim(offline_index, "--no-autostart")) as client:
            res = await client.call_tool(
                "search_memory", {"query": "banco vetorial", "repo": "acme-billing"}
            )
            assert res.is_error is False
            assert res.structured_content["degraded"] is True
            assert res.structured_content["mode_used"] == "lexical"
            assert res.structured_content["hits"][0]["id"] == "D-acme-003"
            status = await client.call_tool("memory_status", {})
            assert status.structured_content["daemon"] == "degraded"
            h = await client.call_tool("get_handoff", {"repo": "acme-billing", "branch": "main"})
            assert h.is_error is False and h.structured_content["degraded"] is True
            w = await client.call_tool(
                "remember", {"text": "não pode gravar", "repo": "acme-billing"}
            )
            assert w.is_error is True
            payload = parse_tool_error(w.content[0].text)  # type: ignore[union-attr]
            assert payload is not None and payload["code"] == "DAEMON_UNAVAILABLE"

    anyio.run(main)


def test_stdio_autostarts_daemon(offline_index: Path) -> None:
    """Without ``--no-autostart`` the shim launches ``memkeep serve`` detached and uses it."""
    env = {
        **_env(),
        "MEMKEEP_EMBEDDING__PROVIDER": "fake",
        "MEMKEEP_SERVER__PORT": str(_free_port()),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "memkeep", "mcp", "--data-dir", str(offline_index)],
        env=env,
    )

    async def main() -> None:
        async with Client(params) as client:
            res = await client.call_tool("memory_status", {})
            assert res.is_error is False, res.content
            assert res.structured_content["daemon"] == "up"

    try:
        anyio.run(main)
    finally:
        state = offline_index / STATE_FILE
        deadline = time.monotonic() + 10
        while not state.exists() and time.monotonic() < deadline:
            time.sleep(0.2)
        if state.exists():
            pid = json.loads(state.read_text(encoding="utf-8"))["pid"]
            # Windows: may already be reaped with the client's Job Object (D-028)
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGTERM)
    assert state.exists()
