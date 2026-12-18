"""Eval runner (Phase 2 criteria 3 and 4): smoke profile end to end, gates, MLflow, CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from memkeep.cli import app
from memkeep.config import load_settings
from memkeep.eval.runner import (
    EvalReport,
    EvalRunOptions,
    check_gates,
    ci_baseline_payload,
    run_eval,
)
from memkeep.eval.tracking import Tracker, compare

DATASET = Path("datasets/synthetic/v1")


@pytest.fixture(scope="module")
def smoke(tmp_path_factory: pytest.TempPathFactory) -> tuple[EvalReport, Tracker, Path]:
    base = tmp_path_factory.mktemp("eval")
    uri = f"sqlite:///{(base / 'mlruns.db').as_posix()}"
    tracker = Tracker(uri)
    report = run_eval(
        dataset=DATASET,
        profile="smoke",
        tracker=tracker,
        settings=load_settings(None, {"data_dir": str(base / "d")}),
        options=EvalRunOptions(scratch=base / "scratch"),
    )
    return report, tracker, base


def test_smoke_profile_meets_the_ci_gates(smoke: tuple[EvalReport, Tracker, Path]) -> None:
    report, _, _ = smoke
    assert report.failures == []
    ret = {r.name: r for r in report.results["retrieval"]}
    assert set(ret) == {"B0", "B1", "H1", "A1", "A2"}
    assert ret["B1"].metrics["recall_at_10"] >= 0.70
    assert ret["H1"].metrics["current_vs_old_acc"] >= 0.90
    assert all(r.metrics["poison_leak_rate"] == 0 for r in (ret["B0"], ret["B1"], ret["H1"]))
    assert report.get("redaction", "redaction") is not None
    red = report.results["redaction"][0].metrics
    assert red["redaction_recall"] == 1.0 and red["redaction_fp_rate"] <= 0.02


def test_ablations_show_what_they_are_meant_to_show(
    smoke: tuple[EvalReport, Tracker, Path],
) -> None:
    report, _, _ = smoke
    ret = {r.name: r.metrics for r in report.results["retrieval"]}
    # A2 (supersede ignored) loses the "current vs old" ordering that H1 keeps.
    assert ret["A2"]["current_vs_old_acc"] < ret["H1"]["current_vs_old_acc"]
    # A1 (abandoned branches searchable) leaks poison tokens that H1 never returns.
    assert ret["A1"]["poison_probe_leak_rate"] > 0 == ret["H1"]["poison_probe_leak_rate"]


def test_decisions_with_a_perfect_scripted_model_have_no_invariant_violations(
    smoke: tuple[EvalReport, Tracker, Path],
) -> None:
    report, _, _ = smoke
    m = report.get("decisions", "L0-fake")
    assert m is not None
    assert m.metrics["invariant_violations"] == 0
    assert m.metrics["extract_f1"] == 1.0
    assert m.metrics["supersede_precision"] == 1.0 and m.metrics["supersede_recall"] == 1.0
    assert m.metrics["evidence_validity"] == 1.0
    l3 = report.get("decisions", "L3")
    assert l3 is not None and l3.metrics["extract_precision"] < m.metrics["extract_precision"]


def test_mlflow_runs_and_compare_table(smoke: tuple[EvalReport, Tracker, Path]) -> None:
    _, tracker, _ = smoke
    uri = tracker.uri
    assert uri is not None
    rows = compare(uri, "memkeep-retrieval", "recall_at_10")
    assert [r[0] for r in rows] == ["A1", "A2", "B0", "B1", "H1"]
    assert all(v is not None and 0 < v <= 1 for _, v, _ in rows)
    assert {n for n, _, _ in compare(uri, "memkeep-decisions", "extract_f1")} == {"L0-fake", "L3"}
    assert compare(uri, "memkeep-redaction", "redaction_recall")[0][1] == 1.0


def test_regression_gate_names_the_metric(smoke: tuple[EvalReport, Tracker, Path]) -> None:
    report, _, _ = smoke
    base = ci_baseline_payload(report)
    assert check_gates(report, base) == []
    base["retrieval"]["B1"]["recall_at_10"] += 0.05  # B1 "got worse" by 5 p.p.
    failures = check_gates(report, base)
    assert len(failures) == 1 and failures[0].startswith("regression: recall_at_10(B1)")
    base["retrieval"]["B1"]["recall_at_10"] -= 0.035  # 1.5 p.p. is within tolerance
    assert check_gates(report, base) == []


def test_gates_fail_on_poison_and_low_recall(smoke: tuple[EvalReport, Tracker, Path]) -> None:
    report, _, _ = smoke
    b1 = report.get("retrieval", "B1")
    assert b1 is not None
    old = dict(b1.metrics)
    try:
        b1.metrics["recall_at_10"] = 0.5
        b1.metrics["poison_leak_rate"] = 0.1
        msgs = check_gates(report, None)
        assert any("recall_at_10(B1)" in m for m in msgs)
        assert any("poison_leak_rate(B1)" in m for m in msgs)
    finally:
        b1.metrics = old


def test_cli_eval_all_and_compare(tmp_path: Path) -> None:
    runner = CliRunner()
    uri = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    out = tmp_path / "report.json"
    res = runner.invoke(
        app,
        [
            "eval", "all", "--profile", "smoke", "--suites", "redaction", "--dataset",
            str(DATASET), "--mlflow", uri, "--scratch", str(tmp_path / "s"), "--report", str(out),
            "--json",
        ],
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert json.loads(out.read_text("utf-8"))["redaction"]["redaction"]["redaction_recall"] == 1.0
    cmp = runner.invoke(
        app,
        ["eval", "compare", "--experiment", "memkeep-redaction", "--metric", "redaction_recall",
         "--mlflow", uri],
    )  # fmt: skip
    assert cmp.exit_code == 0 and "redaction" in cmp.stdout and "1.0000" in cmp.stdout


def test_cli_eval_refuses_unknown_profile_and_cloud_on_foreign_dataset(tmp_path: Path) -> None:
    runner = CliRunner()
    bad = runner.invoke(app, ["eval", "all", "--profile", "huge"])
    assert bad.exit_code == 2
    (tmp_path / "golden_queries.jsonl").write_text("", encoding="utf-8")
    cloud = runner.invoke(
        app,
        [
            "eval",
            "all",
            "--profile",
            "full",
            "--dataset",
            str(tmp_path),
            "--llm-provider",
            "gemini",
        ],
    )
    assert cloud.exit_code == 2 and "synthetic" in (cloud.stderr or cloud.output)


def test_latency_suite_alone_logs_latency_runs(tmp_path: Path) -> None:
    """Regression: latency results came only from inside the retrieval branch, so
    ``eval all --suites latency`` built the corpus and then logged nothing to memkeep-latency."""
    tracker = Tracker(None)
    report = run_eval(
        dataset=DATASET,
        profile="smoke",
        tracker=tracker,
        settings=load_settings(None, {"data_dir": str(tmp_path / "d")}),
        options=EvalRunOptions(scratch=tmp_path / "scratch", suites=("latency",)),
    )
    experiments = {e for e, _, _ in tracker.runs}
    assert experiments == {"memkeep-latency"}
    names = {n for _, n, _ in tracker.runs}
    assert {"latency-lexical", "latency-hybrid"} <= names
    assert "retrieval" not in report.results
