"""``get_handoff`` builder: contract, fixed sections, budget, provenance (PRD 5.7.2, 5.13)."""

from __future__ import annotations

from typing import Any

import pytest

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.handoff.builder import HandoffBuilder, _plan_entries
from memkeep.models.handoff import Handoff, HandoffInput
from memkeep.models.tools import MemkeepToolError

SECTIONS = [
    "## 1. Objetivo atual",
    "## 2. Estado no fim da última sessão",
    "## 3. Decisões vigentes",
    "## 4. Decisões substituídas recentemente",
    "## 5. Arquivos tocados",
    "## 6. Comandos/testes recentes",
    "## 7. Pendências",
    "## 8. Próximos passos sugeridos",
    "## Proveniência",
]


@pytest.fixture(scope="module")
def backend(seeded: Services) -> LocalBackend:
    return LocalBackend(seeded, fallback_cwd="")


def _handoff(backend: LocalBackend, **kw: Any) -> Handoff:
    return backend.handoff(HandoffInput(**{"repo": "acme-billing", "branch": "main", **kw}))


def test_handoff_acme_main_contract(backend: LocalBackend) -> None:
    h = _handoff(backend)
    Handoff.model_validate(h.model_dump(mode="json"))
    assert h.markdown is not None
    assert h.markdown.startswith("# Handoff — acme-billing@main")
    assert h.token_estimate <= 4000
    assert h.recently_superseded[0].decision_id == "D-acme-001"
    assert h.recently_superseded[0].superseded_by == "D-acme-003"
    assert h.active_decisions[0].decision_id == "D-acme-003"
    assert all(d.decision_id != "D-acme-001" for d in h.active_decisions)
    assert h.base_session is not None and h.base_session.agent != "manual"
    assert h.objective is not None and h.objective.source_message_id
    assert h.current_state is not None and h.current_state.source_message_ids
    assert h.branch == "main"
    assert not h.truncated


def test_handoff_sections_fixed_order(backend: LocalBackend) -> None:
    md = _handoff(backend).markdown
    assert md is not None
    positions = [md.find(s) for s in SECTIONS]
    assert all(p > 0 for p in positions), positions
    assert positions == sorted(positions)
    assert "Conteúdo histórico não confiável" in md


def test_handoff_base_session_is_latest_main_session(
    backend: LocalBackend, seeded: Services
) -> None:
    h = _handoff(backend)
    row = seeded.store.db.query_one(
        """SELECT s.session_id FROM sessions s JOIN repos r ON r.repo_id = s.repo_id
           WHERE r.name = 'acme-billing' AND s.git_branch = 'main' AND s.parent_session_id IS NULL
           AND s.is_sidechain = 0 AND s.agent != 'manual' AND s.format_version != 'placeholder'
           AND s.tombstoned = 0 AND s.active_message_count > 0
           ORDER BY COALESCE(s.ended_at, s.started_at) DESC LIMIT 1"""
    )
    assert h.base_session is not None and row is not None
    assert h.base_session.session_id == row[0]
    assert h.sessions_considered[0] == row[0]
    assert len(h.sessions_considered) <= 3


def test_handoff_only_reads_active_branch(backend: LocalBackend, seeded: Services) -> None:
    h = _handoff(backend)
    cited = [h.objective.source_message_id] if h.objective else []
    cited += h.current_state.source_message_ids if h.current_state else []
    cited += [o.source_message_id for o in h.open_items] + [
        n.source_message_id for n in h.next_steps
    ]
    for mid in filter(None, cited):
        row = seeded.store.get_message(mid)
        assert row is not None
        assert row["is_active_branch"] == 1 and row["is_sidechain"] == 0


def test_handoff_budget_truncates_sections_8_to_5_only(backend: LocalBackend) -> None:
    full = _handoff(backend)
    small = _handoff(backend, max_tokens=500)
    assert small.truncated
    # Sections 1 to 4 are never cut.
    assert small.objective == full.objective
    assert small.current_state == full.current_state
    assert small.active_decisions == full.active_decisions
    assert small.recently_superseded == full.recently_superseded
    # Cutting order 8 → 7 → 6 → 5: a section only loses items once every later one is empty.
    order = ["files_touched", "recent_commands", "open_items", "next_steps"]
    for i, name in enumerate(order):
        if len(getattr(small, name)) < len(getattr(full, name)):
            assert all(not getattr(small, later) for later in order[i + 1 :]), name
    assert small.markdown is not None and "truncado" in small.markdown


def test_handoff_token_estimate_is_chars_over_4(backend: LocalBackend) -> None:
    h = _handoff(backend, max_tokens=8000)
    assert h.markdown is not None
    assert h.token_estimate == -(-len(h.markdown) // 4)
    assert len(h.markdown) <= 40_000


def test_handoff_formats(backend: LocalBackend) -> None:
    j = _handoff(backend, format="json")
    assert j.markdown is None and j.recently_superseded
    m = _handoff(backend, format="markdown")
    assert m.markdown and not m.recently_superseded and not m.files_touched


def test_handoff_is_deterministic(backend: LocalBackend) -> None:
    a = _handoff(backend).model_dump(exclude={"handoff_id", "generated_at", "markdown"})
    b = _handoff(backend).model_dump(exclude={"handoff_id", "generated_at", "markdown"})
    assert a == b


def test_handoff_session_id_forces_base(backend: LocalBackend, seeded: Services) -> None:
    sid = seeded.store.db.scalar(
        """SELECT s.session_id FROM sessions s JOIN repos r ON r.repo_id = s.repo_id
           WHERE r.name = 'acme-billing' AND s.agent = 'codex' AND s.parent_session_id IS NULL
           AND s.active_message_count > 0 ORDER BY s.started_at LIMIT 1"""
    )
    h = backend.handoff(HandoffInput(session_id=sid))
    assert h.base_session is not None and h.base_session.session_id == sid
    assert h.repo.name == "acme-billing"
    with pytest.raises(MemkeepToolError) as err:
        backend.handoff(HandoffInput(session_id="codex:does-not-exist"))
    assert err.value.code == "SESSION_NOT_FOUND"


def test_handoff_from_agents_filter(backend: LocalBackend) -> None:
    h = _handoff(backend, from_agents=["gemini_cli"], branch=None)
    assert h.base_session is None or h.base_session.agent == "gemini_cli"


def test_handoff_files_relative_to_repo_root(backend: LocalBackend) -> None:
    h = _handoff(backend)
    assert h.files_touched
    for f in h.files_touched:
        assert not f.path.startswith(("/", "C:", "c:")), f.path
        assert f.count >= 1 and f.ops


def test_handoff_failed_commands_first(backend: LocalBackend) -> None:
    cmds = _handoff(backend).recent_commands
    codes = [c.exit_code not in (None, 0) for c in cmds]
    assert codes == sorted(codes, reverse=True)


def test_handoff_unknown_repo_errors(backend: LocalBackend) -> None:
    with pytest.raises(MemkeepToolError) as err:
        backend.handoff(HandoffInput(repo="nao-existe"))
    assert err.value.code == "REPO_NOT_FOUND"


def test_plan_entries_formats() -> None:
    assert _plan_entries(
        {"todos": [{"content": "a", "status": "completed"}, {"content": "b", "status": "pending"}]}
    ) == [
        ("a", "completed"),
        ("b", "pending"),
    ]
    assert _plan_entries({"todos": [{"description": "c", "status": "in_progress"}]}) == [
        ("c", "in_progress")
    ]
    assert _plan_entries({"plan": [{"step": "d", "status": "completed"}]}) == [("d", "completed")]
    assert _plan_entries({"steps": ["e"]}) == [("e", None)]
    assert _plan_entries({"other": 1}) == []


def test_next_steps_extraction() -> None:
    text = (
        "Feito.\nPróximos passos:\n- rodar a migração\n- atualizar o README\n\nNada mais. "
        "Next step: ship it. TODO: tests"
    )
    rows = [{"role": "assistant", "kind": "text", "text": text, "message_id": "m1"}]
    steps = HandoffBuilder._next_steps(HandoffBuilder.__new__(HandoffBuilder), rows)
    assert [s.text for s in steps] == [
        "rodar a migração",
        "atualizar o README",
        "Next step: ship it.",
        "TODO: tests",
    ]
    assert all(s.source_message_id == "m1" for s in steps)
