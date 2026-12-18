"""``get_handoff(summary_mode="llm")``: rewrite sections 1, 2, 8 with validated citations,
extractive fallback otherwise, local model only (PRD 5.13, RF-28)."""

from __future__ import annotations

import re
from typing import Any

import pytest

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.handoff.llm_summary import HandoffSummary, SummarySentence, sentence_problem
from memkeep.llm.gateway import LlmGateway
from memkeep.llm.providers import FakeChat
from memkeep.models.handoff import Handoff, HandoffInput

from conftest import clone_services  # isort: skip


def _ask(svc: Services, **kw: Any) -> Handoff:
    return LocalBackend(svc, fallback_cwd="").handoff(
        HandoffInput(repo="acme-billing", branch="main", summary_mode="llm", **kw)
    )


def _ids(user: str) -> tuple[str | None, str | None]:
    obj = re.search(r"## objective \(source_message_id: ([^)]+)\)", user)
    st = re.search(r"## current_state \(source_message_id: ([^)]+)\)", user)
    return (obj.group(1) if obj else None, st.group(1) if st else None)


def _first_words(text: str, n: int = 6) -> str:
    return " ".join(re.sub(r"[`>*#\[\]|]", " ", text).split()[:n])


@pytest.fixture
def svc(seeded: Services, tmp_path: Any) -> Services:
    s = clone_services(seeded, tmp_path / "data")
    s.settings.llm.provider = "fake"
    return s


def _install(svc: Services, respond: Any) -> FakeChat:
    chat = FakeChat([respond] * 5)
    svc._gateway = LlmGateway(svc.settings, svc.db, clients={"fake": chat})
    return chat


def test_llm_summary_rewrites_only_sections_1_2_8_when_citations_hold(svc: Services) -> None:
    base = LocalBackend(svc, fallback_cwd="").handoff(
        HandoffInput(repo="acme-billing", branch="main")
    )

    def respond(schema: Any, system: str, user: str) -> HandoffSummary:
        obj_id, st_id = _ids(user)
        assert obj_id and st_id
        return HandoffSummary(
            objective=[
                SummarySentence(text=_first_words(base.objective.text), source_message_id=obj_id)  # type: ignore[union-attr]
            ],
            current_state=[
                SummarySentence(
                    text=_first_words(base.current_state.text),  # type: ignore[union-attr]
                    source_message_id=st_id,
                )
            ],
            next_steps=[],
        )

    chat = _install(svc, respond)
    out = _ask(svc)
    assert len(chat.calls) == 1 and chat.calls[0][0] == "HandoffSummary"
    assert any("reescritas pelo modelo local" in w for w in out.warnings), out.warnings
    assert out.objective is not None and base.objective is not None
    assert len(out.objective.text) <= len(base.objective.text)
    assert out.objective.source_message_id == base.objective.source_message_id
    # Sections 3 to 7 are untouched, and the rewritten text is still quoted + sourced.
    assert out.active_decisions == base.active_decisions
    assert out.files_touched == base.files_touched
    assert out.recent_commands == base.recent_commands
    assert out.open_items == base.open_items
    assert out.markdown is not None and "[fonte: msg" in out.markdown
    # Empty next_steps from the model keeps the extractive section 8.
    assert out.next_steps == base.next_steps


def test_llm_summary_with_hallucinated_content_falls_back_to_extractive(svc: Services) -> None:
    base = LocalBackend(svc, fallback_cwd="").handoff(
        HandoffInput(repo="acme-billing", branch="main")
    )

    def respond(schema: Any, system: str, user: str) -> HandoffSummary:
        obj_id, st_id = _ids(user)
        assert obj_id and st_id
        return HandoffSummary(
            objective=[
                SummarySentence(text="Migrar tudo para zzfoo_v9.py", source_message_id=obj_id)
            ],
            current_state=[],
            next_steps=[],
        )

    _install(svc, respond)
    out = _ask(svc)
    assert any(w.startswith("llm_summary_rejected") for w in out.warnings)
    assert not any("zzfoo" in w for w in out.warnings)  # the warning carries no model text
    assert out.objective == base.objective and out.current_state == base.current_state
    assert out.next_steps == base.next_steps


def test_llm_summary_citation_must_match_the_section(svc: Services) -> None:
    def respond(schema: Any, system: str, user: str) -> HandoffSummary:
        return HandoffSummary(
            objective=[SummarySentence(text="objetivo", source_message_id="m-inexistente")]
        )

    _install(svc, respond)
    out = _ask(svc)
    assert any("citation_not_in_section" in w for w in out.warnings)


def test_llm_summary_unavailable_keeps_extractive(svc: Services) -> None:
    svc.settings.llm.provider = "ollama"
    svc.settings.llm.ollama_model = ""  # no local model configured
    svc._gateway = LlmGateway(svc.settings, svc.db)
    out = _ask(svc)
    assert any(w.startswith("llm_summary_unavailable") for w in out.warnings)
    assert out.objective is not None and out.markdown


def test_llm_summary_model_error_keeps_extractive(svc: Services) -> None:
    _install(svc, RuntimeError("boom"))
    out = _ask(svc)
    assert any(w.startswith("llm_summary_unavailable: LlmCallError") for w in out.warnings)
    assert out.markdown is not None and "## 1. Objetivo atual" in out.markdown


def test_llm_summary_never_uses_the_cloud_even_when_the_repo_allows_it(svc: Services) -> None:
    rid = svc.db.scalar("SELECT repo_id FROM repos WHERE name = 'acme-billing'")
    svc.db.execute(
        "UPDATE repos SET is_confidential = 0, allow_cloud_llm = 1 WHERE repo_id = ?", (rid,)
    )
    svc.settings.llm.provider = "gemini"
    svc.settings.llm.ollama_model = "local-model"
    chat = FakeChat([RuntimeError("stop")], provider="ollama", model="local-model")
    svc._gateway = LlmGateway(svc.settings, svc.db, clients={"ollama": chat})
    out = _ask(svc)
    assert len(chat.calls) == 1  # the local client was asked, Gemini never built
    rows = svc.db.query("SELECT provider, is_cloud, purpose FROM llm_calls")
    assert [(r["provider"], r["is_cloud"], r["purpose"]) for r in rows] == [
        ("ollama", 0, "handoff_summary")
    ]
    assert any(w.startswith("llm_summary_unavailable") for w in out.warnings)


def test_extractive_mode_never_calls_the_model(svc: Services) -> None:
    chat = _install(svc, RuntimeError("must not be called"))
    LocalBackend(svc, fallback_cwd="").handoff(HandoffInput(repo="acme-billing", branch="main"))
    assert chat.calls == []


@pytest.mark.parametrize(
    ("sentence", "source", "expected"),
    [
        ("Usar httpx no cliente", "Vamos usar httpx no cliente de pagamentos", None),
        ("Editar src/app/main.py", "Vamos usar httpx no cliente", "unsupported_token"),
        ("Rodar 42 testes", "Rodar testes", "unsupported_token"),
        ("Implementar fila distribuída resiliente", "Vamos usar httpx", "low_support"),
        ("Decisão", "decisão tomada", None),
    ],
)
def test_sentence_problem(sentence: str, source: str, expected: str | None) -> None:
    assert sentence_problem(sentence, source) == expected


def test_judge_scores_summaries_and_counts_judge_failures(svc: Services) -> None:
    """The judge harness (RAGAS/DeepEval in production) with scripted callables: faithfulness is
    asked for every scope whose summary was accepted, relevancy for 50 questions, and a judge that
    raises is a counted failure, not a crash."""
    from memkeep.eval.handoff import scopes_of
    from memkeep.eval.judge import Judge, run_judge

    def respond(schema: Any, system: str, user: str) -> HandoffSummary:
        obj_id, _ = _ids(user)
        obj = re.search(r"## objective .*?\n(.*?)(?:\n\n|$)", user, re.S)
        sentence = _first_words(obj.group(1)) if obj else "x"
        return HandoffSummary(
            objective=[SummarySentence(text=sentence, source_message_id=obj_id or "")]
            if obj_id
            else []
        )

    chat = FakeChat([respond] * 100)
    svc._gateway = LlmGateway(svc.settings, svc.db, clients={"fake": chat})
    queries = [{"filters": {"repo": "acme-billing", "branch": "main"}}]
    seen: list[tuple[str, list[str]]] = []
    state = {"n": 0}

    def faithfulness(response: str, contexts: list[str]) -> float:
        seen.append((response, contexts))
        return 0.5

    def relevancy(question: str, answer: str) -> float:
        state["n"] += 1
        if state["n"] % 5 == 0:
            raise ValueError("judge returned invalid JSON")
        return 1.0

    judge = Judge(faithfulness, relevancy, lambda q, ctx: f"answer to {q} using {len(ctx)} chars")
    assert scopes_of(queries) == [("acme-billing", "main")]
    res = run_judge(svc, queries, judge, n_questions=10)
    m = res.metrics
    assert m["faithfulness_scored"] == 1.0 and m["ragas_faithfulness"] == 0.5
    assert len(seen) == 1 and seen[0][1], "the extractive sections are the contexts"
    assert m["questions_scored"] == 8.0 and m["answer_relevancy"] == 1.0
    assert m["judge_json_failure_rate"] == round(2 / 11, 4)  # 2 of 10 questions + 1 faithfulness


def test_judge_event_loop_is_shared_across_calls() -> None:
    """Regression: `asyncio.run` closed the loop after the first faithfulness call, so an async
    client reused for the next one failed with "Event loop is closed"."""
    import asyncio

    from memkeep.eval.judge import PersistentLoop

    seen: list[asyncio.AbstractEventLoop] = []

    async def probe() -> int:
        seen.append(asyncio.get_running_loop())
        return len(seen)

    loop = PersistentLoop()
    try:
        assert [loop.run(probe()), loop.run(probe())] == [1, 2]
        assert seen[0] is seen[1] and not seen[0].is_closed()
    finally:
        loop.close()


def test_judge_turns_off_library_telemetry_but_respects_the_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The local judge must not phone home: DeepEval and RAGAS telemetry are opted out before
    the libraries are imported, unless the user already chose a value."""
    from memkeep.eval.judge import JUDGE_TELEMETRY_OFF, quiet_judge_telemetry

    for key in JUDGE_TELEMETRY_OFF:
        monkeypatch.setenv(key, "x")  # records the original value, restored after the test
        monkeypatch.delenv(key)
    monkeypatch.setenv("RAGAS_DO_NOT_TRACK", "false")  # explicit user choice wins
    quiet_judge_telemetry()
    import os

    assert os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] == "1"
    assert os.environ["RAGAS_DO_NOT_TRACK"] == "false"
