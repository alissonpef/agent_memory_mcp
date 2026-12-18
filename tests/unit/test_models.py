"""Pydantic boundary models: invariants, RedactedText guard and tool input validation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from memkeep.eval.datasets import secret_material
from memkeep.models.canonical import Agent, make_message_id, make_session_id
from memkeep.models.decisions import Decision, normalize_quote, quote_in_text, slugify_topic
from memkeep.models.guards import RedactedText, ResidualSecretError, require_redacted
from memkeep.models.search import SEARCH_MEMORY_DESCRIPTION, SearchHit, SearchMemoryInput
from memkeep.models.tools import RememberInput

TS = datetime(2026, 11, 20, 14, 3, tzinfo=UTC)


def _decision(**over: Any) -> Decision:
    base: dict[str, Any] = {
        "decision_id": "D-acme-003",
        "repo_id": "git:github.com/acme-org/acme-billing",
        "topic": "vector-store",
        "title": "Usar sqlite-vec",
        "statement": "Usar sqlite-vec como banco vetorial",
        "valid_from": TS,
        "confidence": 0.9,
        "created_by": "manual",
        "supersedes": ["D-acme-001"],
        "evidence": [
            {
                "message_id": "codex:s:item-41",
                "session_id": "codex:s",
                "agent": "codex",
                "ts": TS,
                "quote": "sqlite-vec",
            }
        ],
    }
    base.update(over)
    return Decision.model_validate(base)


def test_decision_invariants() -> None:
    assert _decision().status == "active"
    with pytest.raises(ValidationError, match="superseded decision requires"):
        _decision(status="superseded")
    with pytest.raises(ValidationError, match="active decision cannot"):
        _decision(superseded_by="D-acme-009")
    with pytest.raises(ValidationError, match="cannot supersede itself"):
        _decision(supersedes=["D-acme-003"])
    with pytest.raises(ValidationError):
        _decision(evidence=[])
    with pytest.raises(ValidationError):
        _decision(topic="Vector Store")


def test_quote_helpers() -> None:
    assert normalize_quote("  Usar\n SQLITE-vec ") == "usar sqlite-vec"
    assert quote_in_text("usar  sqlite-vec", "Decidimos: Usar SQLite-vec como banco")
    assert not quote_in_text("", "anything")
    assert slugify_topic("Vector Store / Embeddings!") == "vector-store-embeddings"


def test_redacted_text_rejects_residual_secret() -> None:
    _, value = secret_material("github_pat", 3)
    with pytest.raises(ResidualSecretError):
        RedactedText.validate(f"token {value}")
    assert RedactedText.validate("nothing secret here") == "nothing secret here"

    class Holder(BaseModel):
        text: RedactedText

    with pytest.raises(ValidationError):
        Holder(text=f"export GITHUB_TOKEN={value}")
    assert Holder(text="[REDACTED:github-pat:0a1b2c3d]").text.startswith("[REDACTED")
    assert isinstance(require_redacted(RedactedText.trusted("ok")), RedactedText)
    with pytest.raises(TypeError):
        require_redacted("raw text that skipped the Redactor")


def test_search_input_bounds_and_defaults() -> None:
    inp = SearchMemoryInput(query="banco vetorial")
    assert inp.limit == 8 and inp.mode == "hybrid" and inp.include_discarded is False
    for bad in ({"query": "x"}, {"query": "ok", "limit": 0}, {"query": "ok", "limit": 51}):
        with pytest.raises(ValidationError):
            SearchMemoryInput.model_validate(bad)
    assert SEARCH_MEMORY_DESCRIPTION.strip()


def test_search_hit_marks_untrusted_and_caps_snippet() -> None:
    fields = SearchHit.model_fields
    assert fields["untrusted_content"].default is True
    assert any(getattr(m, "max_length", None) == 600 for m in fields["snippet"].metadata)


def test_remember_input_limits() -> None:
    assert RememberInput(text="nota").kind == "note"
    with pytest.raises(ValidationError):
        RememberInput(text="x" * 2001)
    with pytest.raises(ValidationError):
        RememberInput(text="ok", kind="other")  # type: ignore[arg-type]


def test_ids() -> None:
    assert make_message_id(Agent.CODEX, "019a", "item-41") == "codex:019a:item-41"
    assert make_session_id("claude_code", "abc") == "claude_code:abc"
    with pytest.raises(ValueError):
        make_session_id("unknown", "abc")
