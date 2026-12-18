"""MLflow tracking for the eval (PRD 6.4). Experiments: memkeep-retrieval, -decisions,
-redaction, -latency, -handoff."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import platform
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psutil

from memkeep.config import Settings
from memkeep.eval.retrieval import ExperimentResult

EXPERIMENTS = (
    "memkeep-retrieval",
    "memkeep-decisions",
    "memkeep-redaction",
    "memkeep-latency",
    "memkeep-handoff",
)


def _git_sha() -> str:
    git_bin = shutil.which("git")
    if not git_bin:
        return "none"
    try:
        out = subprocess.run(  # noqa: S603  # fixed git rev-parse command
            [git_bin, "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return out.stdout.strip() or "none"
    except (OSError, subprocess.SubprocessError):
        return "none"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "none"


def hardware() -> dict[str, Any]:
    gpu = "none"
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            out = subprocess.run(  # noqa: S603  # fixed nvidia-smi query command
                [nvidia_smi, "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            gpu = (
                out.stdout.strip().splitlines()[0] if out.returncode == 0 and out.stdout else "none"
            )
        except (OSError, subprocess.SubprocessError):
            pass
    return {
        "cpu_model": platform.processor() or platform.machine(),
        "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "gpu": gpu,
    }


def common_params(settings: Settings, dataset: Path, root: Path | None = None) -> dict[str, str]:
    root = root or Path.cwd()
    hw = hardware()
    s = settings.search
    return {
        "git_sha": _git_sha(),
        "uv_lock_sha256": _sha256(root / "uv.lock")[:16],
        "dataset_version": json.loads((dataset / "MANIFEST.json").read_text("utf-8")).get(
            "dataset_version", "?"
        ),
        "dataset_manifest_sha256": _sha256(dataset / "MANIFEST.json")[:16],
        "rrf_k": str(s.rrf_k),
        "w_lex": str(s.w_lex),
        "w_dense": str(s.w_dense),
        "n_lex": str(s.n_lex),
        "n_dense": str(s.n_dense),
        "llm_provider": settings.llm.provider,
        "llm_model": settings.llm.ollama_model
        if settings.llm.provider == "ollama"
        else settings.llm.gemini_model
        if settings.llm.provider == "gemini"
        else "fake",
        "hardware": json.dumps(hw),
        "os": f"{platform.system()} {platform.release()}",
    }


class Tracker:
    """Thin wrapper so the eval runs without MLflow (``uri=None``) and tests can inspect runs."""

    def __init__(self, uri: str | None) -> None:
        self.uri = uri
        self.runs: list[tuple[str, str, ExperimentResult]] = []
        self._mlflow: Any = None
        if uri:
            import mlflow  # noqa: PLC0415  # optional [eval] dependency loaded when tracking URI is set

            mlflow.set_tracking_uri(uri)
            self._mlflow = mlflow

    @contextmanager
    def _silence(self) -> Any:
        logger = logging.getLogger("mlflow")
        old = logger.level
        logger.setLevel(logging.ERROR)
        try:
            yield
        finally:
            logger.setLevel(old)

    def log(
        self,
        experiment: str,
        res: ExperimentResult,
        params: dict[str, str],
        tags: dict[str, str] | None = None,
        artifacts: dict[str, str] | None = None,
    ) -> None:
        self.runs.append((experiment, res.name, res))
        if self._mlflow is None:
            return
        mlflow = self._mlflow
        with self._silence():
            mlflow.set_experiment(experiment)
            with mlflow.start_run(run_name=res.name):
                mlflow.log_params(
                    {k: str(v)[:500] for k, v in {**params, **res.params}.items()}
                    if not res.skipped
                    else {**params, "skipped": res.skipped[:400]}
                )
                mlflow.set_tags(
                    {"experiment_id": res.name, "description": res.description, **(tags or {})}
                )
                for k, v in res.metrics.items():
                    if isinstance(v, int | float) and math.isfinite(v):
                        mlflow.log_metric(k, float(v))
                if res.per_query:
                    mlflow.log_text(
                        "\n".join(
                            json.dumps(r, ensure_ascii=False, default=str) for r in res.per_query
                        ),
                        "per_query.jsonl",
                    )
                for name, text in (artifacts or {}).items():
                    mlflow.log_text(text, name)


def compare(uri: str, experiment: str, metric: str) -> list[tuple[str, float | None, str]]:
    """Latest run of every experiment id (B0, B1, ...) in ``experiment``, as
    ``(name, metric value, description)`` sorted by name."""
    import mlflow  # noqa: PLC0415  # optional [eval] dependency loaded on demand

    mlflow.set_tracking_uri(uri)
    runs = mlflow.search_runs(experiment_names=[experiment], order_by=["start_time DESC"])
    out: dict[str, tuple[float | None, str]] = {}
    for _, r in runs.iterrows():
        name = r.get("tags.experiment_id") or r.get("tags.mlflow.runName")
        if not name or name in out:
            continue
        val = r.get(f"metrics.{metric}")
        desc = str(r.get("tags.description") or "")
        out[str(name)] = (
            None if val is None or (isinstance(val, float) and math.isnan(val)) else float(val),
            desc,
        )
    return [(k, v[0], v[1]) for k, v in sorted(out.items())]


def default_uri() -> str:
    return os.environ.get("MLFLOW_TRACKING_URI", "")
