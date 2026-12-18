"""Poison tokens live only in discarded branches, orphaned/superseded files, request blobs and
``mcp__memkeep__*`` calls; none may reach a default search result or a handoff (PRD 7.1)."""

from __future__ import annotations

import json

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.eval.datasets import SyntheticDataset
from memkeep.models.handoff import HandoffInput
from memkeep.models.search import SearchMemoryInput


def test_no_poison_in_search_or_handoff(
    ingested: Services, synthetic_dataset: SyntheticDataset
) -> None:
    backend = LocalBackend(ingested, fallback_cwd="")
    queries = synthetic_dataset.golden_queries()
    assert len(queries) == 200
    leaks: list[str] = []
    for q in queries:
        f = q.get("filters") or {}
        res = backend.search(
            SearchMemoryInput(
                query=q["query"], repo=f.get("repo"), branch=f.get("branch"), limit=50
            )
        )
        if "POISON-" in res.model_dump_json(exclude={"query"}):
            leaks.append(f"search {q['qid']}")
    scopes = ingested.store.db.query(
        """SELECT DISTINCT r.name, s.git_branch FROM sessions s
           JOIN repos r ON r.repo_id = s.repo_id
           WHERE s.parent_session_id IS NULL AND s.agent != 'manual'"""
    )
    repos = {name for name, _ in scopes}
    assert len(repos) == 6
    for name, branch in [*scopes, *((n, None) for n in repos)]:
        h = backend.handoff(HandoffInput(repo=name, branch=branch, max_tokens=8000))
        if "POISON-" in h.model_dump_json():
            leaks.append(f"handoff {name}@{branch}")
    assert leaks == []
    # The tokens are really in the index (stored, but never surfaced): the guard is not vacuous.
    row = ingested.store.db.query_one(
        """SELECT s.repo_id, m.text FROM messages m JOIN sessions s ON s.session_id = m.session_id
           WHERE m.text LIKE '%POISON-%' AND m.kind = 'text' AND m.is_active_branch = 0 LIMIT 1"""
    )
    assert row is not None
    token = next(t["token"] for t in synthetic_dataset.poison_tokens() if t["token"] in row["text"])
    probe = SearchMemoryInput(
        query=token, repo=row["repo_id"], mode="lexical", include_discarded=True
    )

    def hits_json(req: SearchMemoryInput) -> str:
        return json.dumps([h.model_dump(mode="json") for h in backend.search(req).hits])

    assert token in hits_json(probe)
    assert token not in hits_json(probe.model_copy(update={"include_discarded": False}))
