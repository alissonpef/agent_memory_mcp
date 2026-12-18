"""Dataset serializer and CLI entry point for synthetic dataset generation."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from memkeep.eval.synthetic.generator import Generator
from memkeep.eval.synthetic.models import DATASET_VERSION, GENERATOR_VERSION, SessionPlan, dumps
from memkeep.eval.synthetic.planner import AGENT_COUNTS, assign_features, plan_sessions
from memkeep.eval.synthetic.render_gemini_agy import build_agy_db, sqlite_logical_hash


def _write_jsonl(out_dir: Path, name: str, rows: list[dict[str, Any]]) -> None:
    (out_dir / name).write_bytes(("".join(dumps(r) + "\n" for r in rows)).encode())


def _write_manifest(gen: Generator, out_dir: Path, counts: dict[str, Any]) -> None:
    manifest_files: dict[str, dict[str, Any]] = {}
    for f in sorted(out_dir.rglob("*")):
        if not f.is_file() or f.name == "MANIFEST.json":
            continue
        rel = f.relative_to(out_dir).as_posix()
        if f.suffix == ".db":
            manifest_files[rel] = {"logical_sha256": sqlite_logical_hash(f)}
        else:
            manifest_files[rel] = {
                "sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
                "bytes": f.stat().st_size,
            }
    manifest = {
        "dataset_version": DATASET_VERSION,
        "generator_version": GENERATOR_VERSION,
        "seed": gen.seed,
        "counts": counts,
        "files": manifest_files,
    }
    (out_dir / "MANIFEST.json").write_bytes(
        (json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode()
    )


def write_dataset(gen: Generator, out_dir: Path, plans: list[SessionPlan]) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    for rel, data in sorted(gen.out.files.items()):
        dest = out_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    agy_db = out_dir / "homes/antigravity/.gemini/antigravity/conversation_summaries.db"
    agy_db.parent.mkdir(parents=True, exist_ok=True)
    build_agy_db(agy_db, gen._agy_rows)
    gen.index_timestamps()
    decisions = gen.decision_records()
    gen.check_decision_order(decisions)
    queries = gen.golden_queries(decisions)
    secrets, _, poison = gen.scan_planted()
    negatives = gen.negatives_records()
    _write_jsonl(out_dir, "golden_decisions.jsonl", decisions)
    _write_jsonl(out_dir, "golden_queries.jsonl", queries)
    secret_rows = [
        {k: s[k] for k in ("secret_id", "type", "n", "sha256", "file", "line", "json_path")}
        for s in secrets
    ]
    _write_jsonl(out_dir, "planted_secrets.jsonl", secret_rows)
    _write_jsonl(out_dir, "negatives.jsonl", negatives)
    placement = {p["token"]: p["placement"] for p in gen.poison}
    missing = set(placement) - {p["token"] for p in poison}
    if missing or len(poison) != len(placement):
        raise RuntimeError(f"poison tokens not rendered: {sorted(missing)}")
    poison_rows = [
        {"token": p["token"], "placement": placement.get(p["token"], "?"), "files": p["files"]}
        for p in poison
    ]
    _write_jsonl(out_dir, "poison_tokens.jsonl", poison_rows)
    sessions = [
        {
            "session_id": gen.out.session_ids.get(p.sid),
            "agent": p.agent,
            "repo": p.repo.name,
            "branch": p.branch,
            "cwd": p.cwd,
            "format": p.fmt if p.agent == "gemini_cli" else "jsonl",
            "features": sorted(p.features),
            "lang": p.lang,
            "parent": p.parent_sid,
        }
        for p in plans
    ]
    _write_jsonl(out_dir, "sessions.jsonl", sessions)
    counts = {
        "sessions_main": {a: sum(1 for p in plans if p.agent == a) for a in AGENT_COUNTS},
        "claude_subagent_files": sum(1 for p in plans if "subagent" in p.features),
        "golden_queries": len(queries),
        "golden_decisions": len(decisions),
        "planted_secret_instances": len(secrets),
        "planted_secrets_unique": len({s["secret_id"] for s in secrets}),
        "negatives": len(negatives),
        "poison_tokens": len(poison),
    }
    _write_manifest(gen, out_dir, counts)


def generate(seed: int, out_dir: Path) -> dict[str, Any]:
    gen = Generator(seed)
    plans = plan_sessions(gen.rng)
    assign_features(plans, gen.rng)
    inject = gen.place_decisions(plans)
    facts = gen.make_facts(plans)
    gen.build_turns(plans, inject, facts)
    gen.pin_q0007(plans)
    gen.render(plans)
    write_dataset(gen, out_dir, plans)
    manifest: dict[str, Any] = json.loads((out_dir / "MANIFEST.json").read_text("utf-8"))
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--seed", type=int, default=20261213)
    ap.add_argument("--out", type=Path, default=Path("datasets/synthetic/v1"))
    args = ap.parse_args()
    manifest = generate(args.seed, args.out)
    sys.stdout.write(json.dumps(manifest["counts"], indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
