"""Unexpected failures never leak exception text (which may quote transcripts) into logs or
responses, and concurrent first use of the lazy services is safe (regressions, D-028)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient

from mcp import Client
from memkeep.config import load_settings
from memkeep.daemon import build_services
from memkeep.embed.fake import HashEmbedder
from memkeep.mcp_server.tools import build_server, parse_tool_error
from memkeep.web.app import create_app

SECRETISH = "conteudo-sensivel-do-historico"


class Exploding:
    def __getattr__(self, name: str) -> Any:
        def boom(*_: Any) -> Any:
            raise ValueError(f"failed while reading {SECRETISH}")

        return boom


def test_rest_500_has_no_exception_text(caplog: pytest.LogCaptureFixture) -> None:
    app = create_app(Exploding(), token="t" * 43, port=8765)
    with caplog.at_level(logging.DEBUG), TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.get(
            "/api/search", params={"query": "abc"}, headers={"authorization": "Bearer " + "t" * 43}
        )
    assert r.status_code == 500
    assert r.json() == {"code": "INTERNAL", "message": "ValueError", "candidates": []}
    assert SECRETISH not in caplog.text
    assert "internal error ValueError" in caplog.text


def test_mcp_tool_internal_error_has_no_exception_text(caplog: pytest.LogCaptureFixture) -> None:
    async def main() -> None:
        async with Client(build_server(Exploding())) as client:
            res = await client.call_tool("memory_status", {})
            assert res.is_error is True
            text = res.content[0].text  # type: ignore[union-attr]
            assert SECRETISH not in text
            assert (parse_tool_error(text) or {}).get("code") == "INTERNAL"

    with caplog.at_level(logging.DEBUG):
        anyio.run(main)
    assert SECRETISH not in caplog.text


def test_lazy_services_are_built_once_across_threads(tmp_path: Path) -> None:
    settings = load_settings(
        None, {"data_dir": str(tmp_path / "data"), "embedding": {"provider": "fake"}}
    )
    svc = build_services(settings, embedder=HashEmbedder(dim=384))  # real ChromaStore, built lazily
    seen: list[tuple[int, int]] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def grab() -> None:
        try:
            barrier.wait()
            seen.append((id(svc.vectors), id(svc.pipeline)))
        except BaseException as exc:  # noqa: BLE001  # collects worker thread failure for assertion
            errors.append(exc)

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    svc.close()
    assert errors == []
    assert len(seen) == 8 and len(set(seen)) == 1


def test_rest_request_validation_error_does_not_echo_the_body() -> None:
    """Regression: FastAPI's default 422 copied the request body (note text) into the response.
    Invalid bodies now get the tool-error contract (INVALID_ARGUMENT, 400) without input."""
    app = create_app(Exploding(), token="t" * 43, port=8765)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        r = c.post(
            "/api/memories",
            json={"title": SECRETISH, "kind": "note"},  # "text" is missing
            headers={"authorization": "Bearer " + "t" * 43},
        )
    assert r.status_code == 400
    assert SECRETISH not in r.text
    body = r.json()
    assert body["code"] == "INVALID_ARGUMENT"
    assert "text" in body["message"]
