"""Converters of external datasets (no network: tiny fixtures with the real column shapes)."""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from memkeep.config import load_settings
from memkeep.daemon import build_services
from memkeep.embed.fake import HashEmbedder
from memkeep.eval.corpus import CorpusOptions, build_corpus
from memkeep.models.search import SearchRequest
from memkeep.paths import discover_agent_roots
from memkeep.search.service import SearchRuntime, SearchService
from memkeep.store.vectors import InMemoryVectorStore


def _load(name: str) -> ModuleType:
    mapping = {
        "convert_longmemeval": "memkeep.eval.converters.longmemeval",
        "convert_swe_traj": "memkeep.eval.converters.swe_traj",
    }
    return import_module(mapping[name])


def _ingest(homes: Path, data: Path):  # type: ignore[no-untyped-def]
    settings = load_settings(None, {"data_dir": str(data), "embedding": {"provider": "fake"}})
    svc = build_services(settings, embedder=HashEmbedder(dim=384), vectors=InMemoryVectorStore())
    stats = svc.pipeline.ingest_all(discover_agent_roots([homes]), full=True)
    assert stats.files_error == 0
    svc.embed_pending()
    return svc


LME = [
    {
        "question_id": "ku1",
        "question_type": "knowledge-update",
        "question": "Which database does the project use now?",
        "answer": "PostgreSQL",
        "question_date": "2023/05/30 (Tue) 10:00",
        "haystack_dates": ["2023/05/20 (Sat) 02:21", "2023/05/28 (Sun) 09:00"],
        "haystack_session_ids": ["s_old", "s_new"],
        "answer_session_ids": ["s_new"],
        "haystack_sessions": [
            [
                {"role": "user", "content": "We use MySQL for the project."},
                {"role": "assistant", "content": "Noted: MySQL."},
            ],
            [
                {
                    "role": "user",
                    "content": "We migrated the project to PostgreSQL.",
                    "has_answer": True,
                },
                {"role": "assistant", "content": "Great, PostgreSQL it is."},
            ],
        ],
    },
    {
        "question_id": "ms1",
        "question_type": "multi-session",
        "question": "ignored type",
        "answer": "x",
        "haystack_sessions": [],
        "haystack_session_ids": [],
        "answer_session_ids": [],
    },
    {
        "question_id": "ab1_abs",
        "question_type": "single-session-user",
        "question": "What is the capital of Atlantis?",
        "answer": "n/a",
        "haystack_dates": ["2023/05/20 (Sat) 02:21"],
        "haystack_session_ids": ["a1"],
        "answer_session_ids": [],
        "haystack_sessions": [[{"role": "user", "content": "I like hiking."}]],
    },
]


def test_longmemeval_conversion_labels_point_at_ingested_messages(tmp_path: Path) -> None:
    mod = _load("convert_longmemeval")
    out = tmp_path / "lme"
    assert mod.convert(LME, out, mod.DEFAULT_TYPES, None) == 2  # the multi-session one is skipped
    queries = [json.loads(x) for x in (out / "queries.jsonl").read_text("utf-8").splitlines()]
    by_type = {q["type"]: q for q in queries}
    assert set(by_type) == {"knowledge_update", "abstention"}
    assert by_type["abstention"]["relevant_message_ids"] == []
    ku = by_type["knowledge_update"]
    assert len(ku["relevant_message_ids"]) == 1  # only the turn marked has_answer

    svc = _ingest(out / "homes", tmp_path / "data")
    try:
        ids = {r[0] for r in svc.db.query("SELECT message_id FROM messages")}
        assert ku["relevant_message_ids"][0] in ids
        search = SearchService(
            svc.store,
            svc.settings,
            SearchRuntime(vectors=svc.vectors, embedder=svc.embedder),
        )
        res = search.search(
            SearchRequest(query=ku["query"], repo=ku["filters"]["repo"], rerank="off"),
            fallback_cwd="",
        )
        top = {m for h in res.hits for m in h.message_ids}
        assert ku["relevant_message_ids"][0] in top
    finally:
        svc.close()


def test_longmemeval_date_parsing_and_filter() -> None:
    mod = _load("convert_longmemeval")
    assert mod.parse_date("2023/05/20 (Sat) 02:21").isoformat().startswith("2023-05-20T02:21")
    assert mod.parse_date(None).year == 2023
    assert mod.wanted({"question_id": "x_abs"}, ("abstention",)) == "abstention"
    assert mod.wanted({"question_id": "x", "question_type": "temporal"}, mod.DEFAULT_TYPES) is None


def test_swe_traj_conversion_and_attribution(tmp_path: Path) -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")

    mod = _load("convert_swe_traj")
    rows = [
        {
            "instance_id": "psf__requests-1",
            "model_name": "m",
            "trajectory": [
                {"role": "system", "text": "you are an agent"},
                {"role": "user", "text": "Fix the redirect bug"},
                {"role": "ai", "text": "Let me look at sessions.py"},
            ],
        },
        {"instance_id": "short", "model_name": "m", "trajectory": [{"role": "user", "text": "x"}]},
    ]
    src = tmp_path / "shard.parquet"
    pq.write_table(pa.Table.from_pylist(rows), src)
    out = tmp_path / "swe"
    assert mod.main(["--input", str(src), "--out", str(out), "--limit", "10"]) == 0
    assert "CC BY 4.0" in (out / "ATTRIBUTION.md").read_text("utf-8")
    meta = json.loads((out / "SOURCE.json").read_text("utf-8"))
    assert meta["converted"] == 1 and len(meta["sha256"]) == 64  # the 1-turn trajectory is skipped
    assert mod.main(["--input", str(src), "--out", str(out), "--expect-sha256", "0" * 64]) == 2
    svc = _ingest(out / "homes", tmp_path / "data")
    try:
        assert svc.db.scalar("SELECT COUNT(*) FROM messages") == 2  # system prompt dropped
    finally:
        svc.close()


def test_eval_corpus_can_ingest_distractors(tmp_path: Path) -> None:
    swe = _load("convert_swe_traj")
    swe.convert(
        [{"instance_id": "a__b-1", "trajectory": [
            {"role": "user", "text": "Fix the flaky test"}, {"role": "ai", "text": "Looking."}]}],
        tmp_path / "noise",
        10,
    )  # fmt: skip
    plain = build_corpus(
        Path("datasets/synthetic/v1"), tmp_path / "a", CorpusOptions(seed_decisions=False)
    )
    noisy = build_corpus(
        Path("datasets/synthetic/v1"),
        tmp_path / "b",
        CorpusOptions(seed_decisions=False, distractors=tmp_path / "noise" / "homes"),
    )

    def _msg_count(corpus: Any) -> Any:
        return corpus.services.db.scalar("SELECT COUNT(*) FROM messages")

    try:
        assert _msg_count(noisy) == _msg_count(plain) + 2
    finally:
        plain.close()
        noisy.close()
