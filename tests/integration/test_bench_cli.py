"""`memkeep bench` (RNF-01/03/06) and the latency helpers it uses."""

from __future__ import annotations

import json
import math
from pathlib import Path

from typer.testing import CliRunner

from memkeep.cli import app
from memkeep.eval.latency import percentile, summarize

QUERIES = Path("datasets/synthetic/v1/golden_queries.jsonl")


def test_percentile_is_nearest_rank() -> None:
    values = [float(v) for v in range(1, 101)]
    assert percentile(values, 50) == 50.0
    assert percentile(values, 95) == 95.0
    assert percentile(values, 100) == 100.0
    assert percentile([7.0], 95) == 7.0
    assert math.isnan(percentile([], 95))
    s = summarize([1.0, 2.0, 3.0, 4.0])
    assert s["n"] == 4 and s["p50_ms"] == 2.0 and s["max_ms"] == 4.0


def test_bench_latency_handoff_memory_report_real_samples(
    synthetic_homes: Path, tmp_data_dir: Path
) -> None:
    runner = CliRunner()
    base = ["--data-dir", str(tmp_data_dir)]
    fake = ["--embedder", "fake"]  # never load (or download) a real model in tests
    res = runner.invoke(
        app,
        [
            "ingest",
            *base,
            "--homes",
            str(synthetic_homes),
            "--embedder",
            "fake",
            "--no-embed",
            "--profile",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    profile = json.loads(res.stdout)["profile"]
    assert profile["peak_rss_mb"] is not None and profile["peak_rss_mb"] > 0

    res = runner.invoke(
        app,
        [
            "bench",
            "latency",
            *base,
            "--queries",
            str(QUERIES),
            "--mode",
            "lexical",
            "--repeat",
            "1",
            "--embedder",
            "fake",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    lat = json.loads(res.stdout)
    n_queries = sum(1 for line in QUERIES.read_text(encoding="utf-8").splitlines() if line)
    assert lat["queries"] == n_queries
    assert lat["n"] + sum(lat["errors"].values()) == n_queries
    assert lat["modes_used"] == {"lexical": lat["n"]}
    assert 0 < lat["p50_ms"] <= lat["p95_ms"] <= lat["max_ms"]
    assert lat["via"] == "in-process"

    res = runner.invoke(
        app,
        ["bench", "handoff", *base, *fake, "--queries", str(QUERIES), "--repeat", "1", "--json"],
    )
    assert res.exit_code == 0, res.output
    ho = json.loads(res.stdout)
    assert ho["scopes"] > 1
    assert ho["n"] == ho["scopes"] and not ho["errors"]
    assert 0 < ho["p50_ms"] <= ho["p95_ms"]

    res = runner.invoke(
        app,
        ["bench", "memory", *base, "--repo", "acme-billing", "--embedder", "fake", "--json"],
    )
    assert res.exit_code == 0, res.output
    mem = json.loads(res.stdout)
    assert mem["target"] == "in-process"
    assert mem["rss_loaded_mb"] > 0 and mem["peak_rss_mb"] + 1.0 >= mem["rss_loaded_mb"]
