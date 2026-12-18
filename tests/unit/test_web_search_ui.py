"""The UI's result-count control must reach the search service."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from memkeep.models.search import SearchMemoryInput, SearchResponse
from memkeep.web.routes_ui import build_ui_router


class SearchBackend:
    def __init__(self) -> None:
        self.requests: list[SearchMemoryInput] = []

    def repos(self) -> list[dict[str, str]]:
        return [{"repo_id": "one", "name": "One"}, {"repo_id": "two", "name": "Two"}]

    def branches(self, repo: str | None) -> list[str]:
        return []

    def search(self, request: SearchMemoryInput) -> SearchResponse:
        self.requests.append(request)
        return SearchResponse(query=request.query, mode_used="hybrid")


def test_search_result_limit_and_scope() -> None:
    backend = SearchBackend()
    app = FastAPI()
    app.include_router(build_ui_router(backend, token="unused"))  # noqa: S106  # test-only unused token
    client = TestClient(app)

    default = client.get("/search", params={"q": "teste"})
    assert default.status_code == 200
    assert backend.requests[-1].all_repos is True
    assert backend.requests[-1].limit == 20

    selected = client.get("/search", params={"q": "teste", "repo": "one", "limit": 50})
    assert selected.status_code == 200
    assert backend.requests[-1].repo == "one"
    assert backend.requests[-1].limit == 50
    assert 'value="50" selected' in selected.text
    assert "Limit: 50" in selected.text

    fragment = client.get(
        "/search", params={"q": "teste", "limit": 35}, headers={"HX-Request": "true"}
    )
    assert fragment.status_code == 200
    assert backend.requests[-1].limit == 35
    assert "Limit: 35" in fragment.text

    filtered = client.get("/search", params={"q": "teste", "mode": "lexical", "agent": "codex"})
    assert filtered.status_code == 200
    assert backend.requests[-1].mode == "lexical"
    assert backend.requests[-1].agents == ["codex"]

    invalid = client.get("/search", params={"q": "teste", "limit": 51})
    assert "result count (1 to 50)" in invalid.text
    assert backend.requests[-1].mode == "lexical"
