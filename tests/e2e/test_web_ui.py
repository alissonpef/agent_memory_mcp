"""Web UI v1 (Phase 2, criterion 8): /decisions, /review, /repos over the Starlette TestClient."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import clone_services, start_pending_review
from fastapi.testclient import TestClient

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.web.app import create_app
from memkeep.web.security import COOKIE_NAME, load_or_create_token

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def env(seeded: Services, tmp_path: Path) -> Iterator[tuple[Services, TestClient, str]]:
    svc = clone_services(seeded, tmp_path / "data")
    token = load_or_create_token(tmp_path / "tok")
    app = create_app(LocalBackend(svc, fallback_cwd=""), token=token, port=PORT)
    with TestClient(app, base_url=BASE) as client:
        client.cookies.set(COOKIE_NAME, token)
        yield svc, client, token
    svc.close()


def test_decisions_page_shows_active_title_and_superseded_marker(
    env: tuple[Services, TestClient, str],
) -> None:
    _, client, _ = env
    page = client.get("/decisions", params={"repo": "acme-billing"})
    assert page.status_code == 200
    html = page.text
    assert "Usar sqlite-vec como banco vetorial" in html  # D-acme-003
    assert "D-acme-001" in html and "substituída" in html
    assert "por <code>D-acme-003</code>" in html
    assert 'href="/decisions/D-acme-003"' in html
    only_active = client.get("/decisions", params={"repo": "acme-billing", "status": "active"})
    assert "D-acme-001" not in only_active.text and "D-acme-003" in only_active.text
    assert "acme-billing" in client.get("/decisions").text  # repo picker without a repo


def test_decision_history_page_has_chain_and_mermaid(
    env: tuple[Services, TestClient, str],
) -> None:
    _, client, _ = env
    html = client.get("/decisions/D-acme-003").text
    assert html.index("Usar ChromaDB") < html.index("Usar sqlite-vec")  # oldest first
    assert "D-acme-001 --&gt; D-acme-003" in html  # autoescaped Mermaid source
    assert client.get("/decisions/D-nope").status_code == 200  # error page, not a crash
    assert "DECISION_NOT_FOUND" in client.get("/decisions/D-nope").text


def test_review_page_lists_open_items_and_post_resolves(
    env: tuple[Services, TestClient, str],
) -> None:
    svc, client, _ = env
    assert "Nada para revisar" in client.get("/review").text
    _, review_id = start_pending_review(svc, title="Usar httpx <b>x</b>")
    html = client.get("/review").text
    assert "1 item(ns) aberto(s)" in html
    assert "Usar httpx &lt;b&gt;x&lt;/b&gt;" in html and "<b>x</b>" not in html  # untrusted text
    r = client.post(
        f"/review/{review_id}",
        content="action=edit&title=Titulo+corrigido",
        headers={"content-type": "application/x-www-form-urlencoded", "origin": BASE},
        follow_redirects=False,
    )
    assert r.status_code == 303 and "edited" in r.headers["location"]
    assert "Nada para revisar" in client.get("/review").text
    titles = {d["title"] for d in svc.db.query("SELECT title FROM decisions")}
    assert "Titulo corrigido" in titles
    bad = client.post(
        "/review/R-unknown",
        content="action=accept",
        headers={"content-type": "application/x-www-form-urlencoded", "origin": BASE},
    )
    assert bad.status_code == 200 and "DECISION_NOT_FOUND" in bad.text


def test_repos_page_toggles_privacy_flags(env: tuple[Services, TestClient, str]) -> None:
    svc, client, _ = env
    rid = svc.db.scalar("SELECT repo_id FROM repos WHERE name = 'acme-billing'")
    assert "acme-billing" in client.get("/repos").text

    def post(mode: str) -> int:
        return client.post(
            "/repos",
            content=f"repo_id={rid}&mode={mode}",
            headers={"content-type": "application/x-www-form-urlencoded", "origin": BASE},
            follow_redirects=False,
        ).status_code

    def flags() -> tuple[int, int]:
        row = svc.db.query_one(
            "SELECT is_confidential, allow_cloud_llm FROM repos WHERE repo_id = ?", (rid,)
        )
        return int(row["is_confidential"]), int(row["allow_cloud_llm"])

    assert flags() == (1, 0)  # default: confidential, local only
    assert post("cloud") == 303 and flags() == (0, 1)
    assert post("local") == 303 and flags() == (0, 0)
    assert post("confidential") == 303 and flags() == (1, 0)
    assert (
        client.post(  # unknown mode is refused with the reason, flags untouched
            "/repos",
            content=f"repo_id={rid}&mode=bogus",
            headers={"content-type": "application/x-www-form-urlencoded", "origin": BASE},
        ).status_code
        == 200
    )
    assert flags() == (1, 0)


def test_ui_posts_reject_foreign_origin(env: tuple[Services, TestClient, str]) -> None:
    _, client, _ = env
    r = client.post(
        "/repos",
        content="repo_id=x&mode=cloud",
        headers={
            "content-type": "application/x-www-form-urlencoded",
            "origin": "https://evil.example",
        },
    )
    assert r.status_code == 403


def test_rest_decisions_and_repo_patch(env: tuple[Services, TestClient, str]) -> None:
    svc, client, token = env
    auth = {"authorization": f"Bearer {token}"}
    r = client.get("/api/decisions", params={"repo": "acme-billing", "status": "all"}, headers=auth)
    assert r.status_code == 200
    assert {d["decision_id"] for d in r.json()["decisions"]} >= {"D-acme-001", "D-acme-003"}
    h = client.get("/api/decisions/D-acme-003/history", headers=auth).json()
    assert [i["decision"]["decision_id"] for i in h["chain"]] == ["D-acme-001", "D-acme-003"]
    t = client.get(
        "/api/decisions/topic/vector-store/history", params={"repo": "acme-billing"}, headers=auth
    ).json()
    assert len(t["chain"]) == 2
    assert client.get("/api/decisions/D-nope/history", headers=auth).status_code == 404
    assert client.get("/api/review", headers=auth).json() == {"reviews": []}
    rid = svc.db.scalar("SELECT repo_id FROM repos WHERE name = 'acme-billing'")
    bad = client.patch(f"/api/repos/{rid}", json={"allow_cloud_llm": True}, headers=auth)
    assert bad.status_code == 400  # still confidential: the policy refuses
    ok = client.patch(
        f"/api/repos/{rid}", json={"is_confidential": False, "allow_cloud_llm": True}, headers=auth
    )
    assert ok.status_code == 200 and ok.json()["allow_cloud_llm"] is True
    assert client.patch("/api/repos/nope", json={}, headers=auth).status_code == 404


def test_status_page_and_fragment_show_operational_state(
    env: tuple[Services, TestClient, str],
) -> None:
    svc, client, _ = env
    page = client.get("/status")
    assert page.status_code == 200
    assert 'hx-get="/status/fragment"' in page.text and "Atraso do índice" in page.text
    frag = client.get("/status/fragment")
    assert frag.status_code == 200 and "<html" not in frag.text and "Embedder" in frag.text
    svc.db.execute(
        "INSERT INTO llm_calls(provider, model, purpose, is_cloud, status, created_at) "
        "VALUES ('ollama', 'm', 'extract', 0, 'ok', '2026-12-14T10:00:00.000Z')"
    )
    assert "extract" in client.get("/status/fragment").text


def test_metrics_endpoint_exposes_prometheus_series(env: tuple[Services, TestClient, str]) -> None:
    from memkeep.metrics import METRICS, SEARCH_LATENCY

    _, client, token = env
    auth = {"authorization": f"Bearer {token}"}
    assert client.get("/api/metrics").status_code == 401  # token required, like the rest
    before = METRICS.snapshot().get(f"{SEARCH_LATENCY}_count", 0)
    client.get(
        "/api/search", params={"query": "banco vetorial", "repo": "acme-billing"}, headers=auth
    )
    r = client.get("/api/metrics", headers=auth)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    body = r.text
    for series in (
        "memkeep_search_latency_ms_bucket",
        "memkeep_ingest_lines_total",
        "memkeep_redactions_total",
        "memkeep_parse_errors_total",
    ):
        assert series in body, series
    assert 'le="+Inf"' in body and "# TYPE memkeep_search_latency_ms histogram" in body
    assert METRICS.snapshot()[f"{SEARCH_LATENCY}_count"] == before + 1
