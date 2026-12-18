"""Decision consolidation policy, alias mapping, and supersede verification tests."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from memkeep.backend import LocalBackend
from memkeep.consolidate.heuristics import select_segments
from memkeep.consolidate.prompts import resolve_alias
from memkeep.consolidate.runner import Consolidator
from memkeep.daemon import Services
from memkeep.llm.gateway import LlmGateway
from memkeep.llm.policy import PolicyBlockedError
from memkeep.llm.providers import FakeChat
from memkeep.llm.ratelimit import RateLimitedError
from memkeep.models.tools import MemkeepToolError

SEGMENT_ROWS_SQL = (
    "SELECT message_id, role, kind, text, tool_calls_json, ts FROM messages ORDER BY ts"
)
REPO = "git:acme/demo"
SESSION = "claude_code:consol-1"
CHAIN = [
    ("user", "Vamos usar requests como cliente HTTP do serviço."),
    ("assistant", "Certo, requests fica como cliente HTTP."),
    ("user", "Decidimos trocar requests por httpx, por causa do suporte a async."),
    ("assistant", "Ok, httpx passa a ser o cliente HTTP."),
    ("user", "Agora vamos usar aiohttp em vez de httpx para o streaming."),
]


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


def _decisions(svc: Services) -> dict[str, Any]:
    return {r["title"]: r for r in svc.db.query("SELECT * FROM decisions ORDER BY valid_from")}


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


def test_confidential_repo_never_calls_cloud(services_factory: Callable[..., Services]) -> None:
    svc = services_factory(llm={"provider": "gemini"})
    cloud = FakeChat([], provider="gemini")
    cons = Consolidator(svc, LlmGateway(svc.settings, svc.db, clients={"gemini": cloud}))
    try:
        _repo(svc, confidential=True)
        _session(svc, CHAIN)
        with pytest.raises(PolicyBlockedError) as exc:
            cons.run(SESSION)
        assert exc.value.code == "CLOUD_LLM_BLOCKED"
        assert svc.db.scalar("SELECT COUNT(*) FROM llm_calls WHERE is_cloud = 1") == 0
        assert [r["status"] for r in svc.db.query("SELECT status FROM llm_calls")] == [
            "blocked_policy"
        ]
        assert (
            svc.db.query_one("SELECT status FROM consolidation_state")["status"] == "skipped_policy"
        )
        assert cloud.calls == []
    finally:
        cons.close()


def test_heuristic_filter_cuts_llm_windows_by_80_percent(
    services_factory: Callable[..., Services],
) -> None:
    """Node 1 sends only windows with decision signals (>= 80% fewer LLM calls)."""
    svc = services_factory()
    _repo(svc)
    texts = [("assistant", f"conversa neutra {i}") for i in range(120)]
    texts[10] = ("user", "Decidimos adotar pytest como runner de testes.")
    texts[100] = ("user", "Vamos trocar o linter por ruff.")
    _session(svc, texts)
    rows = svc.db.query(SEGMENT_ROWS_SQL)
    segments = select_segments(rows)
    all_windows = -(-len(rows) // 12)  # every 12-message window of the session
    assert len(segments) == 2 and all_windows == 10
    assert 1 - len(segments) / all_windows >= 0.8 - 1e-9


def test_model_sees_short_aliases_and_never_the_composite_message_ids(
    make: Callable[..., tuple[Services, Consolidator, FakeChat]],
) -> None:
    """Regression: 7B models cut the long ``agent:session:uuid`` ids down to the last segment, so
    every real extraction was discarded as ``evidence_outside_window``. The prompt now shows
    ``[msg N]`` and the graph maps the model's answer back to the real ids."""
    quote = "Decidimos usar httpx daqui pra frente."
    seen: list[str] = []

    def extract(schema: Any, system: str, user: str) -> dict[str, Any]:
        seen.append(user)
        return {"candidates": [_cand(["3"], quote, title="Usar httpx")]}

    svc, cons, _ = make([extract, _judge("unrelated", quote)])
    _repo(svc)
    ids = _session(
        svc,
        [
            ("user", "Qual cliente HTTP usamos?"),
            ("assistant", "Hoje usamos requests."),
            ("user", quote),
            ("assistant", "Anotado."),
        ],
    )
    res = cons.run(SESSION)
    assert res.status == "done" and res.discards == {}
    assert "[msg 1]" in seen[0] and SESSION not in seen[0]
    row = svc.db.query_one("SELECT decision_id FROM decisions WHERE title = 'Usar httpx'")
    assert row is not None
    ev = [r["message_id"] for r in svc.db.query("SELECT message_id FROM decision_evidence")]
    assert ev == [ids[2]]  # "3" is the third message of the window


def test_resolve_alias_accepts_aliases_and_real_ids() -> None:
    aliases = {"1": "agent:s:aaa", "2": "agent:s:bbb", "E1": "D-X"}
    assert resolve_alias("2", aliases) == "agent:s:bbb"
    assert resolve_alias("[msg 1]", aliases) == "agent:s:aaa"
    assert resolve_alias("msg 2", aliases) == "agent:s:bbb"
    assert resolve_alias("e1", aliases) == "D-X"
    assert resolve_alias("agent:s:zzz", aliases) == "agent:s:zzz"  # unknown stays: discarded later


def test_backend_consolidate_runs_sessions_and_stops_when_the_quota_is_spent(
    make: Callable[..., tuple[Services, Consolidator, FakeChat]],
) -> None:
    """``memkeep consolidate``: plan -> run; a rate limit leaves the session pending and ends the
    batch instead of hammering the provider."""
    quote = "Decidimos usar httpx daqui pra frente."
    svc, cons, _ = make(
        [
            {"candidates": [_cand(["3"], quote, title="Usar httpx")]},
            {
                "candidate_title": "Usar httpx",
                "existing_decision_id": None,
                "relation": "unrelated",
                "justification_quote": quote,
                "confidence": 0.9,
            },
        ]
    )
    _repo(svc)
    for sid in ("claude_code:consol-1", "claude_code:consol-2"):
        _session(
            svc,
            [
                ("user", "Qual cliente HTTP usamos?"),
                ("assistant", "Hoje usamos requests."),
                ("user", quote),
                ("assistant", "Anotado."),
            ],
            sid=sid,
        )
    svc._consolidator = cons
    backend = LocalBackend(svc, fallback_cwd="")
    assert backend.consolidation_plan(repo=REPO) == ["claude_code:consol-1", "claude_code:consol-2"]
    assert backend.consolidation_plan(session_id="claude_code:consol-2") == ["claude_code:consol-2"]
    with pytest.raises(MemkeepToolError, match="session not found"):
        backend.consolidation_plan(session_id="nope")
    out = backend.consolidate(repo=REPO, limit=1)
    assert [r["status"] for r in out.results] == ["done"]
    assert backend.consolidation_plan(repo=REPO) == ["claude_code:consol-2"]  # first is done


def test_judge_is_only_offered_decisions_that_are_not_newer_than_the_candidate(
    make: Callable[..., tuple[Services, Consolidator, FakeChat]],
) -> None:
    """Regression: the real model proposed `supersedes` for decisions dated after the candidate
    (33 `supersede_not_later` discards in the L1 run). Those are no longer offered as similar."""
    quote = "Decidimos usar httpx daqui pra frente."
    seen: list[str] = []

    def judge(schema: Any, system: str, user: str) -> dict[str, Any]:
        seen.append(user)
        return _judge("unrelated", quote)(schema, system, user)

    def extract(schema: Any, system: str, user: str) -> dict[str, Any]:
        return {"candidates": [_cand(["3"], quote, title="Usar httpx")]}

    svc, cons, _ = make([extract, judge])
    _repo(svc)
    _session(
        svc,
        [
            ("user", "Qual cliente?"),
            ("assistant", "requests."),
            ("user", quote),
            ("assistant", "ok"),
        ],
    )
    svc.decisions.insert(
        {
            "decision_id": "D-future",
            "repo_id": REPO,
            "branch": None,
            "topic": "http-client",
            "title": "Cliente HTTP futuro",
            "statement": "Usar aiohttp",
            "rationale": None,
            "alternatives": [],
            "status": "active",
            "valid_from": "2027-06-01T00:00:00.000Z",
            "confidence": 1.0,
            "created_by": "test",
        },
        [],
    )
    res = cons.run(SESSION)
    assert res.status == "done"
    # nothing older to compare with: the judge is never called and the candidate is simply new
    assert seen == []
    assert svc.db.query_one("SELECT 1 FROM decisions WHERE title = 'Usar httpx'") is not None


@pytest.mark.parametrize(
    ("check", "expected_links", "expected_status", "new_decisions"),
    [
        (_check(same_choice=True), set(), "active", 0),
        (_check(same_subject=False), set(), "active", 1),
        (_check(), {"supersedes"}, "superseded", 1),
    ],
    ids=["restatement-is-duplicate", "other-subject-is-new", "real-replacement"],
)
def test_supersede_claim_is_verified_before_it_is_applied(
    make: Callable[..., tuple[Services, Consolidator, FakeChat]],
    check: Callable[..., Any],
    expected_links: set[str],
    expected_status: str,
    new_decisions: int,
) -> None:
    """Regression: 7B models called a restatement or a neighbouring topic a replacement (L1:
    supersede precision 0.23). The claim is checked with a narrow second question."""
    q1, q2 = "Decidimos usar requests.", "Agora vamos trocar requests por httpx."
    holder: list[str] = []

    def extract(schema: Any, system: str, user: str) -> dict[str, Any]:
        return {
            "candidates": [
                _cand(holder[0:1], q1, title="Usar requests"),
                _cand(holder[2:3], q2, title="Usar httpx"),
            ]
        }

    svc, cons, _ = make([extract, _judge("supersedes", q2), check])
    _repo(svc)
    holder += _session(
        svc, [("user", q1), ("assistant", "ok"), ("user", q2), ("assistant", "feito")]
    )
    res = cons.run(SESSION)
    assert res.status == "done", res
    links = {r[0] for r in svc.db.query("SELECT relation FROM decision_links")}
    assert links == expected_links
    old = svc.db.query_one("SELECT status FROM decisions WHERE title = 'Usar requests'")
    assert old is not None and old["status"] == expected_status
    # a restatement adds evidence to the old decision and creates no second decision
    n_new = svc.db.scalar("SELECT COUNT(*) FROM decisions WHERE title = 'Usar httpx'")
    assert n_new == new_decisions


def test_rate_limit_on_supersede_check_resumes_without_repeating_the_judge(make: Any) -> None:
    """Regression: the verification call lived in the judge's node, so a 429 on it re-ran the
    finished RelationJudgement call on resume (one wasted cloud request per hit)."""
    q1, q2 = "Decidimos usar requests.", "Agora vamos trocar requests por httpx."
    holder: list[str] = []

    def extract(schema: Any, system: str, user: str) -> dict[str, Any]:
        return {
            "candidates": [
                _cand(holder[0:1], q1, title="Usar requests"),
                _cand(holder[2:3], q2, title="Usar httpx"),
            ]
        }

    svc, cons, chat = make(
        [extract, _judge("supersedes", q2), RateLimitedError("rpm", 30), _check()]
    )
    _repo(svc)
    holder += _session(
        svc, [("user", q1), ("assistant", "ok"), ("user", q2), ("assistant", "feito")]
    )
    first = cons.run(SESSION)
    assert first.status == "pending" and first.retry_after_s == 30
    second = cons.run(SESSION)
    assert second.status == "done", second
    assert [c[0] for c in chat.calls] == [
        "ExtractionResult",
        "RelationJudgement",
        "SupersedeCheck",
        "SupersedeCheck",
    ]
    d = _decisions(svc)
    assert d["Usar requests"]["status"] == "superseded" and d["Usar httpx"]["status"] == "active"
