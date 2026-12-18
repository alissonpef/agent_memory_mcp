"""HTTP hardening of the daemon (RNF-16, PRD 7.1 criterion 7)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.models.search import SearchMemoryInput
from memkeep.web.app import create_app
from memkeep.web.security import COOKIE_NAME, TOKEN_FILE, load_or_create_token

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "t", "version": "0"},
    },
}


@pytest.fixture(scope="module")
def token(tmp_path_factory: pytest.TempPathFactory) -> str:
    return load_or_create_token(tmp_path_factory.mktemp("tok"))


@pytest.fixture(scope="module")
def client(seeded: Services, token: str) -> Iterator[TestClient]:
    app = create_app(LocalBackend(seeded, fallback_cwd=""), token=token, port=PORT)
    with TestClient(app, base_url=BASE) as c:
        yield c


def auth(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def test_api_without_token_is_401(client: TestClient) -> None:
    r = client.get("/api/search", params={"query": "banco vetorial"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_wrong_token_is_401(client: TestClient) -> None:
    assert client.get("/api/status", headers=auth("x" * 43)).status_code == 401


def test_foreign_host_is_400(client: TestClient, token: str) -> None:
    r = client.get("/api/health", headers={"host": "evil.com", **auth(token)})
    assert r.status_code == 400
    assert client.get("/api/health", headers={"host": "evil.com:8765"}).status_code == 400


def test_mcp_with_foreign_origin_is_403(client: TestClient, token: str) -> None:
    r = client.post(
        "/mcp",
        json=INITIALIZE,
        headers={**MCP_HEADERS, **auth(token), "origin": "https://evil.com"},
    )
    assert r.status_code == 403


def test_health_is_public(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok" and r.json()["version"]


def test_mcp_requires_token_and_works_with_it(client: TestClient, token: str) -> None:
    assert client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS).status_code == 401
    ok = client.post(
        "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **auth(token), "origin": BASE}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["result"]["serverInfo"]["name"] == "memkeep"


def test_api_with_token_returns_contracts(client: TestClient, token: str) -> None:
    r = client.get(
        "/api/search",
        params={"query": "banco vetorial", "repo": "acme-billing"},
        headers=auth(token),
    )
    assert r.status_code == 200
    assert r.json()["hits"][0]["id"] == "D-acme-003"
    h = client.get(
        "/api/handoff", params={"repo": "acme-billing", "branch": "main"}, headers=auth(token)
    )
    assert h.status_code == 200 and h.json()["markdown"].startswith("# Handoff — acme-billing@main")
    missing = client.get(
        "/api/search", params={"query": "ab", "repo": "nao-existe"}, headers=auth(token)
    )
    assert missing.status_code == 404 and missing.json()["code"] == "REPO_NOT_FOUND"
    bad = client.get("/api/search", params={"query": "a"}, headers=auth(token))
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_ARGUMENT"


def test_ui_needs_session_cookie(client: TestClient, token: str) -> None:
    client.cookies.clear()
    assert client.get("/").status_code == 401
    assert client.get("/login", params={"token": "nope"}, follow_redirects=False).status_code == 401
    r = client.get("/login", params={"token": token}, follow_redirects=False)
    assert r.status_code == 303
    cookie = r.headers["set-cookie"]
    assert f"{COOKIE_NAME}=" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    page = client.get("/")
    assert page.status_code == 200 and "acme-billing" in page.text
    # The cookie never opens the API: a forged cross-site request has no bearer header.
    assert client.get("/api/status").status_code == 401
    client.cookies.clear()


def test_ui_escapes_untrusted_text(client: TestClient, token: str) -> None:
    client.cookies.set(COOKIE_NAME, token)
    r = client.get("/search", params={"q": "<script>alert(1)</script>", "repo": "acme-billing"})
    assert r.status_code == 200
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;" in r.text
    assert client.get("/static/htmx.min.js").status_code == 200
    client.cookies.clear()


def test_ui_status_and_search_fragments(client: TestClient, token: str) -> None:
    client.cookies.set(COOKIE_NAME, token)
    status = client.get("/status")
    assert status.status_code == 200
    assert "Em funcionamento" in status.text
    assert "Modo offline" in status.text
    assert client.get("/status/fragment").status_code == 200

    page = client.get("/search")
    assert page.status_code == 200
    assert 'id="search-progress"' in page.text
    results = client.get(
        "/search",
        params={"q": "banco vetorial", "repo": "acme-billing"},
        headers={"HX-Request": "true"},
    )
    assert results.status_code == 200
    assert "resultado" in results.text
    assert '<html' not in results.text
    # A search arriving directly from the home page must use the same global
    # scope that the UI displays, even when several repositories exist.
    global_results = client.get("/search", params={"q": "banco vetorial"})
    assert global_results.status_code == 200
    assert "REPO_AMBIGUOUS" not in global_results.text
    assert "resultado" in global_results.text
    client.cookies.clear()


def test_search_opens_matching_message(client: TestClient, token: str, seeded: Services) -> None:
    backend = LocalBackend(seeded, fallback_cwd="")
    result = backend.search(
        SearchMemoryInput(query="sqlite-vec", repo="acme-billing", kinds=["chunk"])
    )
    hit = next(h for h in result.hits if h.session_id and h.message_ids)
    client.cookies.set(COOKIE_NAME, token)
    page = client.get(f"/sessions/{hit.session_id}", params={"message": hit.message_ids[0]})
    assert page.status_code == 200
    assert 'id="mensagem-encontrada"' in page.text
    assert "ao redor do trecho encontrado" in page.text
    missing = client.get(f"/sessions/{hit.session_id}", params={"message": "missing"})
    assert missing.status_code == 200
    assert "não está mais disponível" in missing.text
    client.cookies.clear()


def test_search_stream_reports_completed_stages(client: TestClient, token: str) -> None:
    client.cookies.set(COOKIE_NAME, token)
    response = client.get(
        "/ui/search-progress",
        params={"q": "sqlite-vec", "repo": "acme-billing", "mode": "lexical"},
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    events = [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]
    assert [event["completed"] for event in events] == [0, 1, 2, 3, 4]
    assert "resultados exibidos" in events[-1]["html"]
    assert "<html" not in events[-1]["html"]
    client.cookies.clear()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_token_file_mode_0600(tmp_path: Path) -> None:
    load_or_create_token(tmp_path)
    assert (tmp_path / TOKEN_FILE).stat().st_mode & 0o777 == 0o600


def test_token_is_stable(tmp_path: Path) -> None:
    assert load_or_create_token(tmp_path) == load_or_create_token(tmp_path)
    assert len(load_or_create_token(tmp_path)) >= 40
