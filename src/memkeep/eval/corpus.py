"""The evaluation corpus: the synthetic dataset ingested into a scratch data dir, with the golden
decisions seeded as ground truth (PRD 6.1). Nothing here touches the user's real index."""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from memkeep.config import Settings, load_settings
from memkeep.daemon import Services, build_services
from memkeep.eval.datasets import SyntheticDataset, materialize_tree
from memkeep.paths import discover_agent_roots

log = logging.getLogger(__name__)

DEFAULT_DATASET = Path("datasets/synthetic/v1")


@dataclass
class EvalCorpus:
    dataset: SyntheticDataset
    services: Services
    embedder_provider: str
    embedder_model: str
    scratch: Path

    def close(self) -> None:
        self.services.close()


def eval_settings(
    data_dir: Path, *, provider: str, model: str | None = None, **overrides: Any
) -> Settings:
    emb: dict[str, Any] = {"provider": provider}
    if model:
        emb["model"] = model
    cfg: dict[str, Any] = {"data_dir": str(data_dir), "embedding": emb}
    cfg.update(overrides)
    return load_settings(data_dir / "no-config.toml", cfg)


def seed_golden_decisions(svc: Services, golden: list[dict[str, Any]]) -> int:
    """Insert the golden decisions (with evidence and supersede links) as ground truth."""
    repos = {r["name"]: r["repo_id"] for r in svc.db.query("SELECT repo_id, name FROM repos")}
    have = {
        r[0] for r in svc.db.query("SELECT message_id FROM messages")
    }  # evidence must reference real messages
    n = 0
    with svc.db.tx():
        for g in sorted(golden, key=lambda d: d["valid_from"]):
            repo_id = repos.get(g["repo"])
            if repo_id is None:
                continue
            svc.decisions.insert(
                {
                    "decision_id": g["decision_id"],
                    "repo_id": repo_id,
                    "branch": g.get("branch"),
                    "topic": g["topic"],
                    "title": g["title"],
                    "statement": g["statement"],
                    "rationale": g.get("rationale"),
                    "alternatives": [],
                    "status": "active",
                    "valid_from": g["valid_from"],
                    "confidence": 1.0,
                    "created_by": "golden",
                },
                [(m, g["statement"][:300]) for m in g["evidence_message_ids"] if m in have],
            )
            n += 1
        for g in golden:
            for old in g.get("supersedes") or []:
                if svc.decisions.get(old) is not None and svc.decisions.get(g["decision_id"]):
                    svc.decisions.supersede(old, g["decision_id"], g["valid_from"], "golden")
    return n


def build_corpus(
    dataset_dir: Path,
    scratch: Path,
    *,
    provider: str = "fake",
    model: str | None = None,
    seed_decisions: bool = True,
    distractors: Path | None = None,
    **overrides: Any,
) -> EvalCorpus:
    """Materialize the dataset (real-format fake secrets), ingest it and embed it."""
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir(parents=True)
    root = scratch / "dataset"
    materialize_tree(dataset_dir, root)
    ds = SyntheticDataset(root)
    data_dir = scratch / "data"
    settings = eval_settings(data_dir, provider=provider, model=model, **overrides)
    if provider == "fake":
        from memkeep.embed.fake import HashEmbedder
        from memkeep.store.vectors import InMemoryVectorStore

        svc = build_services(
            settings, embedder=HashEmbedder(dim=384), vectors=InMemoryVectorStore()
        )
    else:
        svc = build_services(settings)
    stats = svc.pipeline.ingest_all(discover_agent_roots([ds.homes]), full=True)
    if stats.files_error:
        raise RuntimeError(f"ingest of the synthetic dataset had {stats.files_error} errors")
    if distractors is not None:
        # public agent trajectories as noise (needle in a haystack); never golden-labelled
        log.info("ingesting distractors from %s", distractors)
        svc.pipeline.ingest_all(discover_agent_roots([distractors]), full=True)
    if seed_decisions:
        seed_golden_decisions(svc, ds.golden_decisions())
    svc.embed_pending()
    return EvalCorpus(ds, svc, provider, model or settings.embedding.model, scratch)


def materialize_copy(dataset_dir: Path, dst: Path) -> SyntheticDataset:
    """A copy of the dataset with the placeholders replaced by real-format fake secrets."""
    if dst.exists():
        shutil.rmtree(dst)
    materialize_tree(dataset_dir, dst)
    return SyntheticDataset(dst)
