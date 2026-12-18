"""Shim plumbing without subprocesses: HttpBackend, failover and the autostart token race."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from memkeep.config import load_settings
from memkeep.mcp_server import stdio_shim
from memkeep.mcp_server.stdio_shim import FailoverBackend, HttpBackend, _refresh, degraded_backend
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import MemkeepToolError, RememberInput
from memkeep.web.security import TOKEN_FILE


def _backend(handler: httpx.MockTransport, cwd: str | None = "/work/acme") -> HttpBackend:
    return HttpBackend("http://127.0.0.1:8765", "tok", cwd=cwd, transport=handler)


def test_http_backend_sends_cwd_token_and_lists() -> None:
    seen: dict[str, object] = {}

    def handle(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers.get("authorization")
        seen["params"] = req.url.params.multi_items()
        return httpx.Response(
            400, json={"code": "INVALID_ARGUMENT", "message": "x", "candidates": []}
        )

    b = _backend(httpx.MockTransport(handle))
    with pytest.raises(MemkeepToolError) as err:
        b.search(SearchMemoryInput(query="banco vetorial", agents=["codex", "gemini_cli"]))
    assert err.value.code == "INVALID_ARGUMENT"
    assert seen["auth"] == "Bearer tok"
    params = seen["params"]
    assert (
        ("cwd", "/work/acme") in params
        and ("agents", "codex") in params
        and ("agents", "gemini_cli") in params
    )


def test_http_backend_keeps_explicit_repo_and_maps_unknown_errors() -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        assert "cwd" not in req.url.params and req.url.params["repo"] == "acme"
        return httpx.Response(502, text="bad gateway")

    with pytest.raises(MemkeepToolError) as err:
        _backend(httpx.MockTransport(handle)).search(SearchMemoryInput(query="ab", repo="acme"))
    assert err.value.code == "INTERNAL"


def test_http_backend_remember_posts_json() -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert req.method == "POST" and req.url.path == "/api/memories"
        assert body["cwd"] == "/work/acme" and body["text"] == "nota"
        return httpx.Response(
            200, json={"id": "manual:x", "status": "stored", "superseded": [], "redactions": 0}
        )

    out = _backend(httpx.MockTransport(handle)).remember(RememberInput(text="nota"))
    assert out.status == "stored"


def test_connection_error_becomes_failover() -> None:
    def handle(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    class Fallback:
        def status(self) -> str:
            return "degraded-answer"

    fb = FailoverBackend(_backend(httpx.MockTransport(handle)), Fallback)
    assert fb._run("status") == "degraded-answer"
    assert fb.primary is None  # sticks to degraded mode afterwards


def test_refresh_reads_token_after_ping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: the daemon may create its token while our ping is still connecting."""
    settings = load_settings(None, {"data_dir": str(tmp_path)})
    http = HttpBackend("http://127.0.0.1:8765", None)

    def ping(timeout: float = 1.0) -> bool:
        (tmp_path / TOKEN_FILE).write_text("fresh-token\n", encoding="utf-8")
        return True

    monkeypatch.setattr(http, "ping", ping)
    assert _refresh(http, settings)
    assert http.client.headers["authorization"] == "Bearer fresh-token"


def test_degraded_backend_without_index(tmp_path: Path) -> None:
    settings = load_settings(None, {"data_dir": str(tmp_path)})
    b = degraded_backend(settings, None)
    with pytest.raises(MemkeepToolError) as err:
        b.status()
    assert err.value.code == "DAEMON_UNAVAILABLE"


def test_connect_without_daemon_and_no_autostart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(HttpBackend, "ping", lambda self, timeout_s=1.0: False)
    spawned: list[object] = []
    monkeypatch.setattr(stdio_shim, "spawn_daemon", lambda *a: spawned.append(a))
    settings = load_settings(None, {"data_dir": str(tmp_path)})
    backend = stdio_shim.connect(settings, autostart=False, serve_argv=["serve"], cwd=None)
    assert backend.primary is None and spawned == []
