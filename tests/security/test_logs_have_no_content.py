"""Logs carry ids, counts and codes, never content (PRD 5.15, R3; Phase 3 criterion 5).

The synthetic dataset (with planted secrets and poison tokens) is ingested, searched, handed off
and consolidated at DEBUG level with the JSON formatter; nothing planted, no poison token and no
stretch of 80+ characters of any message may appear in what was logged.
"""

from __future__ import annotations

import io
import json
import logging
import sys
from pathlib import Path

import pytest

from memkeep.backend import LocalBackend
from memkeep.eval.datasets import SyntheticDataset, all_sensitive_values
from memkeep.logging_setup import MAX_EVENT_CHARS, JsonFormatter, configure_logging
from memkeep.models.handoff import HandoffInput
from memkeep.models.search import SearchRequest
from memkeep.paths import discover_agent_roots

WINDOW = 80


@pytest.fixture
def captured() -> io.StringIO:
    stream = io.StringIO()
    handler = configure_logging("DEBUG", stream=stream)
    yield stream  # type: ignore[misc]
    logging.getLogger().removeHandler(handler)
    logging.getLogger().setLevel(logging.WARNING)


def test_pipeline_search_handoff_and_consolidation_log_no_content(
    captured: io.StringIO,
    materialized_dataset: SyntheticDataset,
    services_factory,  # type: ignore[no-untyped-def]
) -> None:
    svc = services_factory("logs")
    stats = svc.pipeline.ingest_all(discover_agent_roots([materialized_dataset.homes]), full=True)
    assert stats.files_error == 0
    svc.embed_pending()
    backend = LocalBackend(svc, fallback_cwd="")
    backend.search(SearchRequest(query="banco vetorial", repo="acme-billing"))
    backend.handoff(HandoffInput(repo="acme-billing", branch="main"))
    backend.handoff(HandoffInput(repo="acme-billing", branch="main", summary_mode="llm"))  # no LLM
    backend.consolidate(repo="acme-billing", limit=1)  # no model configured: logs a code only

    text = captured.getvalue()
    lines = [json.loads(x) for x in text.splitlines() if x.strip()]
    assert lines, "DEBUG ingestion should have logged something"
    assert all({"ts", "level", "logger", "event"} <= set(x) for x in lines)
    assert all(len(x["event"]) <= MAX_EVENT_CHARS for x in lines)

    planted = all_sensitive_values(materialized_dataset.planted_secrets())
    leaked = [v[:6] for v in planted if v in text]
    assert leaked == []
    poison = [p["token"] for p in materialized_dataset.poison_tokens()]
    assert [t for t in poison if t in text] == []

    # no stretch of a message's text, however it was cut, shows up in the log
    folded = " ".join(text.split())
    seen = 0
    for row in svc.db.query("SELECT text FROM messages WHERE length(text) >= ?", (WINDOW,)):
        body = " ".join(row[0].split())
        for start in range(0, len(body) - WINDOW + 1, 40):
            assert body[start : start + WINDOW] not in folded
        seen += 1
    assert seen > 100


def _raise_secret_error() -> None:
    raise ValueError("secret transcript text")


def test_formatter_truncates_and_never_prints_exception_messages() -> None:
    fmt = JsonFormatter()
    long = "x" * 1000
    rec = logging.LogRecord("t", logging.WARNING, __file__, 1, long, None, None)
    out = json.loads(fmt.format(rec))
    assert len(out["event"]) == MAX_EVENT_CHARS and out["event"].endswith("…")
    try:
        _raise_secret_error()
    except ValueError:
        rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())
    out = json.loads(fmt.format(rec))
    assert out["exc_type"] == "ValueError" and "secret" not in json.dumps(out)


def test_configure_logging_replaces_its_own_handler(tmp_path: Path) -> None:
    root = logging.getLogger()
    before = len(root.handlers)
    h1 = configure_logging("INFO", stream=io.StringIO())
    h2 = configure_logging("INFO", stream=io.StringIO())
    try:
        assert len(root.handlers) == before + 1 and h1 not in root.handlers
    finally:
        root.removeHandler(h2)
        root.setLevel(logging.WARNING)
