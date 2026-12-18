"""Decision consolidation (Phase 2, criterion 2): LangGraph + scripted model, no network."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from memkeep.consolidate.apply import CycleError, LinkSpec, add_link, would_create_cycle
from memkeep.consolidate.heuristics import select_segments
from memkeep.consolidate.runner import Consolidator, RunResult
from memkeep.daemon import Services
from memkeep.llm.gateway import LlmGateway
from memkeep.llm.providers import FakeChat
from memkeep.llm.ratelimit import RateLimitedError

SEGMENT_ROWS_SQL = (
    "SELECT message_id, role, kind, text, tool_calls_json, ts FROM messages ORDER BY ts"
)
REPO = "git:acme/demo"
SESSION = "claude_code:consol-1"


def _repo(svc: Services, *, confidential: bool = False, cloud: bool = False) -> None:
    svc.db.execute(
        "INSERT OR REPLACE INTO repos(repo_id, name, is_confidential, allow_cloud_llm, created_at)"
        " VALUES (?,?,?,?,?)",
        (REPO, "demo", int(confidential), int(cloud), "2026-12-01T00:00:00.000Z"),
    )


def _session(svc: Services, texts: list[tuple[str, str]], *, sid: str = SESSION) -> list[str]:
    """Active-branch session with alternating user/assistant text messages (m0, m1, ...)."""
    store = svc.store
    store.upsert_session(
        {
            "session_id": sid,
            "native_session_id": sid.split(":")[1],
            "agent": "claude_code",
            "title": "demo",
            "started_at": "2026-12-01T10:00:00.000Z",
            "ended_at": "2026-12-01T11:00:00.000Z",
            "repo_id": REPO,
            "git_branch": "main",
            "format_version": "test",
            "branch_source": "native",
        }
    )
    ids = []
    rows = []
    for i, (role, text) in enumerate(texts):
        mid = f"{sid}#m{i}"
        ids.append(mid)
        rows.append(
            {
                "message_id": mid,
                "native_id": f"m{i}",
                "session_id": sid,
                "agent": "claude_code",
                "role": role,
                "kind": "text",
                "ts": f"2026-12-01T10:{i // 60:02d}:{i % 60:02d}.000Z",
                "text": text,
                "raw_type": "test",
                "is_active_branch": 1,
                "is_sidechain": 0,
                "inherited": 0,
                "git_branch": "main",
                "source_offset": i,
                "source_line": i,
                "redaction_count": 0,
            }
        )
    store.upsert_messages(rows)
    store.refresh_session_counts(sid)
    return ids


def _cand(
    ids: list[str],
    quote: str,
    *,
    conf: float = 0.95,
    title: str = "Cliente HTTP",
) -> dict[str, Any]:
    return {
        "topic": "http-client",
        "title": title,
        "statement": "Usar o cliente escolhido",
        "evidence_message_ids": ids,
        "evidence_quotes": [quote],
        "confidence": conf,
    }


def _judge(relation: str, quote: str, conf: float = 0.95) -> Callable[..., dict[str, Any]]:
    def respond(schema: Any, system: str, user: str) -> dict[str, Any]:
        found = re.search(r"id=(E\d+)", user)
        return {
            "candidate_title": "x",
            "existing_decision_id": found.group(1) if found else None,
            "relation": relation,
            "justification_quote": quote,
            "confidence": conf,
        }

    return respond


def _check(*, same_subject: bool = True, same_choice: bool = False) -> Callable[..., Any]:
    def respond(schema: Any, system: str, user: str) -> dict[str, Any]:
        return {
            "old_choice": "a",
            "new_choice": "b",
            "same_subject": same_subject,
            "same_choice": same_choice,
        }

    return respond


@pytest.fixture
def make(
    services_factory: Callable[..., Services],
) -> Iterator[Callable[..., tuple[Services, Consolidator, FakeChat]]]:
    made: list[Consolidator] = []

    def build(responses: list[Any], **llm: Any) -> tuple[Services, Consolidator, FakeChat]:
        svc = services_factory(f"d{len(made)}", llm={"provider": "fake", **llm})
        chat = FakeChat(responses)
        gateway = LlmGateway(svc.settings, svc.db, clients={"fake": chat})
        c = Consolidator(svc, gateway)
        made.append(c)
        return svc, c, chat

    yield build
    for c in made:
        c.close()


def _decisions(svc: Services) -> dict[str, Any]:
    return {r["title"]: r for r in svc.db.query("SELECT * FROM decisions ORDER BY valid_from")}


CHAIN = [
    ("user", "Vamos usar requests como cliente HTTP do serviço."),
    ("assistant", "Certo, requests fica como cliente HTTP."),
    ("user", "Decidimos trocar requests por httpx, por causa do suporte a async."),
    ("assistant", "Ok, httpx passa a ser o cliente HTTP."),
    ("user", "Agora vamos usar aiohttp em vez de httpx para o streaming."),
]


def test_supersede_chain_applied_transactionally(make: Any) -> None:
    ids_holder: list[str] = []

    def extraction(schema: Any, system: str, user: str) -> dict[str, Any]:
        return {
            "candidates": [
                _cand(ids_holder[0:1], "vamos usar requests", title="Usar requests"),
                _cand(ids_holder[2:3], "trocar requests por httpx", title="Usar httpx"),
                _cand(ids_holder[4:5], "vamos usar aiohttp", title="Usar aiohttp"),
            ]
        }

    svc, cons, chat = make(
        [
            extraction,
            _judge("supersedes", "trocar requests por httpx"),
            _check(),
            _judge("supersedes", "vamos usar aiohttp"),
            _check(),
        ]
    )
    _repo(svc)
    ids_holder += _session(svc, CHAIN)
    res = cons.run(SESSION)
    assert res.status == "done", res
    d = _decisions(svc)
    assert {t: r["status"] for t, r in d.items()} == {
        "Usar requests": "superseded",
        "Usar httpx": "superseded",
        "Usar aiohttp": "active",
    }
    a, b, c = d["Usar requests"], d["Usar httpx"], d["Usar aiohttp"]
    assert a["superseded_by"] == b["decision_id"] and a["valid_to"] == b["valid_from"]
    assert b["superseded_by"] == c["decision_id"] and b["valid_to"] == c["valid_from"]
    assert c["valid_to"] is None and c["created_by"] == "llm:fake"
    assert svc.db.scalar("SELECT COUNT(*) FROM decision_links WHERE relation='supersedes'") == 2
    assert svc.db.scalar("SELECT COUNT(*) FROM decision_evidence") == 3
    assert [c[0] for c in chat.calls] == [
        "ExtractionResult",
        "RelationJudgement",
        "SupersedeCheck",
        "RelationJudgement",
        "SupersedeCheck",
    ]
    # a second run with nothing new does nothing
    assert cons.run(SESSION).status == "nothing_to_do"


def test_hallucinated_quote_rejected(make: Any) -> None:
    holder: list[str] = []
    svc, cons, _ = make(
        [
            lambda s, sy, u: {
                "candidates": [
                    _cand(holder[0:1], "citação que nunca foi dita", title="Inventada"),
                    _cand(["outra-sessao#m9"], "vamos usar requests", title="Fora da janela"),
                    _cand(holder[0:1], "vamos usar requests", title="Boa", conf=0.9),
                ]
            }
        ]
    )
    _repo(svc)
    holder += _session(svc, CHAIN)
    res = cons.run(SESSION)
    assert res.status == "done"
    assert res.discards == {"evidence_not_substring": 1, "evidence_outside_window": 1}
    assert list(_decisions(svc)) == ["Boa"]


def test_cycle_rejected(services_factory: Callable[..., Services]) -> None:
    svc = services_factory()
    _repo(svc)
    ids = _session(svc, CHAIN[:1])
    base = {
        "repo_id": REPO,
        "topic": "http-client",
        "statement": "s",
        "alternatives": [],
        "status": "active",
        "confidence": 1.0,
        "created_by": "test",
    }
    for i, d in enumerate("ABC"):
        svc.decisions.insert(
            {**base, "decision_id": d, "title": d, "valid_from": f"2026-12-0{i + 1}T00:00:00.000Z"},
            [(ids[0], "q")],
        )
    svc.decisions.supersede("A", "B", "2026-12-02T00:00:00.000Z", "test")
    svc.decisions.supersede("B", "C", "2026-12-03T00:00:00.000Z", "test")
    assert would_create_cycle(svc.db, "A", "C") and would_create_cycle(svc.db, "A", "A")
    assert not would_create_cycle(svc.db, "D", "A")
    before = svc.db.scalar("SELECT COUNT(*) FROM decision_links")
    with pytest.raises(CycleError):
        add_link(
            svc.db,
            LinkSpec("A", "C", "supersedes", confidence=1.0, created_by="test"),
        )
    assert svc.db.scalar("SELECT COUNT(*) FROM decision_links") == before


def test_low_confidence_goes_to_review_queue_and_resumes(make: Any) -> None:
    holder: list[str] = []
    svc, cons, _ = make(
        [
            lambda s, sy, u: {
                "candidates": [
                    _cand(holder[0:1], "vamos usar requests", title="Talvez requests", conf=0.6),
                    _cand(holder[2:3], "trocar requests por httpx", title="Descartada", conf=0.3),
                ]
            }
        ]
    )
    _repo(svc)
    holder += _session(svc, CHAIN)
    res = cons.run(SESSION)
    assert res.status == "pending" and len(res.open_reviews) == 1
    assert not svc.db.query("SELECT 1 FROM decisions")  # nothing is applied before the review
    row = svc.db.query_one("SELECT * FROM review_queue")
    assert row["status"] == "open" and row["kind"] == "new_decision"
    assert "vamos usar requests" in row["payload"]

    done: RunResult = cons.review(res.open_reviews[0], "accept")
    assert done.status == "done" and not done.open_reviews
    assert done.discards == {"low_confidence": 1}  # the 0.3 candidate, judged after the review
    d = _decisions(svc)
    assert list(d) == ["Talvez requests"] and d["Talvez requests"]["status"] == "active"
    assert svc.db.query_one("SELECT status FROM review_queue")["status"] == "accepted"
    assert svc.db.query_one("SELECT status FROM consolidation_state")["status"] == "done"
    with pytest.raises(Exception, match="already resolved"):
        cons.review(res.open_reviews[0], "accept")


def test_review_reject_and_edit(make: Any) -> None:
    for action, expect in (("reject", []), ("edit", ["Título corrigido"])):
        holder: list[str] = []

        def extract(s: Any, sy: str, u: str, holder: list[str] = holder) -> dict[str, Any]:
            return {"candidates": [_cand(holder[0:1], "vamos usar requests", conf=0.7)]}

        svc, cons, _ = make([extract])
        _repo(svc)
        holder += _session(svc, CHAIN)
        res = cons.run(SESSION)
        edits = {"title": "Título corrigido"} if action == "edit" else None
        cons.review(res.open_reviews[0], action, edits)
        assert list(_decisions(svc)) == expect
        assert svc.db.query_one("SELECT status FROM review_queue")["status"] == (
            "rejected" if action == "reject" else "edited"
        )


def test_rate_limit_checkpoint_resume(make: Any) -> None:
    filler = [("assistant", f"anotação neutra número {i}") for i in range(14)]
    texts = [
        ("user", "Vamos usar requests como cliente HTTP."),
        *filler,
        ("user", "Decidimos migrar para httpx no cliente HTTP."),
    ]
    holder: list[str] = []
    svc, cons, chat = make(
        [
            lambda s, sy, u: {
                "candidates": [_cand(holder[0:1], "vamos usar requests", title="Requests")]
            },
            RateLimitedError("rpd", 3600),
            lambda s, sy, u: {
                "candidates": [_cand(holder[15:16], "migrar para httpx", title="Httpx")]
            },
            _judge("supersedes", "migrar para httpx"),
            _check(),
        ]
    )
    _repo(svc)
    holder += _session(svc, texts)
    assert len(select_segments(svc.db.query(SEGMENT_ROWS_SQL))) == 2

    first = cons.run(SESSION)
    assert first.status == "pending" and first.retry_after_s == 3600
    assert svc.db.query_one("SELECT status FROM consolidation_state")["status"] == "pending"
    assert len(chat.calls) == 2  # segment 1 done, segment 2 hit the limit
    assert not svc.db.query("SELECT 1 FROM decisions")  # validation/apply come after extraction

    second = cons.run(SESSION)  # next day: same thread, resumes at the failed call
    assert second.status == "done", second
    assert [c[0] for c in chat.calls] == [
        "ExtractionResult",
        "ExtractionResult",
        "ExtractionResult",
        "RelationJudgement",
        "SupersedeCheck",
    ]
    assert chat.calls[0][1] != chat.calls[2][1]  # segment 1 was not sent again
    d = _decisions(svc)
    assert d["Requests"]["status"] == "superseded" and d["Httpx"]["status"] == "active"
    audit = [r["status"] for r in svc.db.query("SELECT status FROM llm_calls ORDER BY id")]
    assert audit == ["ok", "rate_limited", "ok", "ok", "ok"]
