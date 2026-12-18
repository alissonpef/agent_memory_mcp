from __future__ import annotations

import pytest

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.models.canonical import Repo
from memkeep.models.search import SearchRequest
from memkeep.models.tools import MemkeepToolError
from memkeep.search.lexical import fts_query, query_terms
from memkeep.search.service import resolve_repo

from conftest import clone_services  # isort: skip


def _backend(svc: Services) -> LocalBackend:
    return LocalBackend(svc, fallback_cwd="")


def test_query_terms_split_identifiers_and_fold() -> None:
    assert query_terms("getHandoff no índice") == ["gethandoff", "get", "handoff", "no", "indice"]
    assert query_terms('src/memkeep/db.py "AND" NEAR(x') == [
        "src/memkeep/db.py",
        "src",
        "memkeep",
        "db",
        "py",
        "and",
        "near",
    ]
    assert fts_query('a "b" c') is None or '"' in (fts_query('a "b" c') or "")
    assert fts_query("  ") is None


@pytest.mark.parametrize(
    "query",
    [
        '"unterminated',
        "a AND OR NOT b",
        "NEAR(x y, 2)",
        "col:val",
        "**",
        "-x",
        "x^2",
        "(((",
        "SELECT * FROM chunks;",
    ],
)
def test_fts_syntax_never_reaches_sqlite(ingested: Services, query: str) -> None:
    res = _backend(ingested).search(SearchRequest(query=query, repo="acme-billing", mode="lexical"))
    assert res.mode_used == "lexical"


def test_current_decision_ranks_first(seeded: Services) -> None:
    res = _backend(seeded).search(SearchRequest(query="banco vetorial", repo="acme-billing"))
    top = res.hits[0]
    assert (top.kind, top.id, top.status) == ("decision", "D-acme-003", "active")
    assert res.resolved_repo is not None and res.resolved_repo.name == "acme-billing"
    assert all(h.id != "D-acme-001" for h in res.hits)
    assert res.mode_used == "hybrid"
    assert top.untrusted_content is True


def test_superseded_included_never_above_successor(seeded: Services) -> None:
    res = _backend(seeded).search(
        SearchRequest(
            query="ChromaDB banco vetorial",
            repo="acme-billing",
            include_superseded=True,
            kinds=["decision"],
        )
    )
    ids = [h.id for h in res.hits]
    assert "D-acme-001" in ids and "D-acme-003" in ids
    assert ids.index("D-acme-003") < ids.index("D-acme-001")
    old = res.hits[ids.index("D-acme-001")]
    assert old.status == "superseded" and old.superseded_by == "D-acme-003"


def test_chunk_hits_carry_provenance(ingested: Services) -> None:
    res = _backend(ingested).search(
        SearchRequest(query="httpx cliente HTTP", repo="acme-billing", kinds=["chunk"])
    )
    assert res.hits
    for h in res.hits:
        assert (
            h.kind == "chunk"
            and h.session_id
            and h.message_ids
            and h.repo_id == res.resolved_repo.repo_id
        )  # type: ignore[union-attr]
        assert len(h.snippet) <= 600
        assert h.branch_source in ("native", "git_head_at_ingest", "unknown")
        assert h.score_components.rrf > 0


def test_modes_and_agent_filter(ingested: Services) -> None:
    b = _backend(ingested)
    lex = b.search(SearchRequest(query="sqlite-vec", repo="acme-billing", mode="lexical"))
    sem = b.search(SearchRequest(query="sqlite-vec", repo="acme-billing", mode="semantic"))
    assert lex.mode_used == "lexical" and sem.mode_used == "semantic"
    assert all(h.score_components.dense_rank is None for h in lex.hits)
    assert all(h.score_components.lexical_rank is None for h in sem.hits)
    only_codex = b.search(
        SearchRequest(query="sqlite-vec", repo="acme-billing", agents=["codex"], kinds=["chunk"])
    )
    assert only_codex.hits and all(h.agent == "codex" for h in only_codex.hits)


def test_branch_filter(ingested: Services) -> None:
    b = _backend(ingested)
    res = b.search(
        SearchRequest(query="teste", repo="acme-billing", branch="main", kinds=["chunk"], limit=50)
    )
    assert res.hits and all(h.branch == "main" for h in res.hits)
    assert res.resolved_repo is not None and res.resolved_repo.branch_filter == "main"


def test_repo_resolution_errors(ingested: Services) -> None:
    b = _backend(ingested)
    with pytest.raises(MemkeepToolError) as e:
        b.search(SearchRequest(query="x y", repo="no-such-repo"))
    assert e.value.code == "REPO_NOT_FOUND"
    with pytest.raises(MemkeepToolError) as e2:
        b.search(SearchRequest(query="x y"))
    assert e2.value.code == "REPO_AMBIGUOUS" and len(e2.value.candidates) == 6
    by_path = b.search(SearchRequest(query="x y", cwd="/home/dev/work/acme-billing/src"))
    assert by_path.resolved_repo is not None and by_path.resolved_repo.name == "acme-billing"
    win = b.search(SearchRequest(query="x y", repo="C:\\Users\\DEV\\work\\acme-billing"))
    assert win.resolved_repo is not None and win.resolved_repo.name == "acme-billing"


def test_dense_index_incomplete_warning(ingested: Services, services_factory) -> None:  # type: ignore[no-untyped-def]
    svc = clone_services(ingested, ingested.data_dir.parent / "incomplete")
    svc.store.db.execute("UPDATE chunks SET embedded_model = NULL")
    res = _backend(svc).search(SearchRequest(query="sqlite-vec", repo="acme-billing"))
    assert "dense_index_incomplete" in res.warnings
    svc.close()


def test_repo_name_prefers_git_twin_during_ingest(services_factory) -> None:  # type: ignore[no-untyped-def]
    """Regression: mid-ingest, a repo exists as path: and git: twins until reconcile runs; a
    search by name must not fail with REPO_AMBIGUOUS in that window."""
    svc = services_factory()
    svc.store.upsert_repo(
        Repo(repo_id="path:aaaa", name="acme-billing", root_path="C:\\w\\acme-billing")
    )
    svc.store.upsert_repo(
        Repo(repo_id="git:bbbb", name="acme-billing", remote_url="https://x/acme-billing")
    )
    assert resolve_repo(svc.store, "acme-billing", None).repo_id == "git:bbbb"
    svc.store.upsert_repo(
        Repo(repo_id="git:cccc", name="acme-billing", remote_url="https://y/acme-billing")
    )
    with pytest.raises(MemkeepToolError) as err:
        resolve_repo(svc.store, "acme-billing", None)
    assert err.value.code == "REPO_AMBIGUOUS"
