"""nebius/SWE-agent-trajectories -> Claude-style transcripts used as *distractors* (PRD 3.4).

Real coding-agent trajectories are noise for the eval: they test whether search still finds the
needle in a haystack, and ingestion throughput. They carry no golden labels. Nothing is
versioned: one parquet shard is downloaded from Hugging Face, its SHA-256 recorded in
``SOURCE.json`` (``--expect-sha256`` pins it) and the output goes to ``.local/external``.

    uv run python -m memkeep.eval.converters.swe_traj --limit 2000
    uv run memkeep eval all --profile full --distractors .local/external/swe-traj/homes

Attribution: the data is nebius/SWE-agent-trajectories, CC BY 4.0
(https://huggingface.co/datasets/nebius/SWE-agent-trajectories); outputs are for local
evaluation only and ``ATTRIBUTION.md`` is written next to them.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from huggingface_hub import HfApi, hf_hub_download

from memkeep.eval.converters.claude_writer import SessionSpec, det_uuid, sha256_file, write_session

REPO_ID = "nebius/SWE-agent-trajectories"
ROLE = {"user": "user", "ai": "assistant", "assistant": "assistant"}
ATTRIBUTION = """\
# Attribution

Distractor transcripts derived from **nebius/SWE-agent-trajectories**
(https://huggingface.co/datasets/nebius/SWE-agent-trajectories), licensed CC BY 4.0
(plus the Llama 3.1 terms for model outputs). Converted by `memkeep.eval.converters.swe_traj`
for local evaluation; not redistributed with the repository.
"""


def turns_of(trajectory: Any) -> list[tuple[str, str]]:
    """``trajectory`` is a list of ``{role, text|content}``; system prompts are dropped."""
    out: list[tuple[str, str]] = []
    for step in trajectory or []:
        role = ROLE.get(str(step.get("role", "")).lower())
        text = step.get("text") or step.get("content") or ""
        if role and isinstance(text, str) and text.strip():
            out.append((role, text))
    return out


MIN_TRAJECTORY_TURNS = 2


def convert(rows: list[dict[str, Any]], out: Path, limit: int) -> int:
    n = 0
    for i, row in enumerate(rows):
        turns = turns_of(row.get("trajectory"))
        if len(turns) < MIN_TRAJECTORY_TURNS:
            continue
        inst = str(row.get("instance_id") or i)
        repo = inst.split("__", maxsplit=1)[0].split("-", maxsplit=1)[0] or "swe"
        session = det_uuid("swe", inst, str(row.get("model_name") or ""), str(i))
        write_session(
            out,
            SessionSpec(
                cwd=f"/swe/{repo}-{i}",
                session=session,
                turns=turns,
                start=datetime(2024, 1, 1, tzinfo=UTC),
            ),
        )
        n += 1
        if n >= limit:
            break
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--limit", type=int, default=2000)
    ap.add_argument("--input", type=Path, help="Use this parquet file instead of downloading.")
    ap.add_argument("--out", type=Path, default=Path(".local/external/swe-traj"))
    ap.add_argument("--expect-sha256")
    args = ap.parse_args(argv)

    src = args.input
    if src is None:
        shards = sorted(
            f
            for f in HfApi().list_repo_files(REPO_ID, repo_type="dataset")
            if f.endswith(".parquet")
        )
        if not shards:
            sys.stderr.write("error: no parquet shard found in the dataset repository\n")
            return 2
        src = Path(hf_hub_download(REPO_ID, shards[0], repo_type="dataset"))
    digest = sha256_file(src)
    sys.stdout.write(f"source: {src.name} sha256={digest}\n")
    if args.expect_sha256 and args.expect_sha256.lower() != digest:
        sys.stderr.write("error: sha256 differs from --expect-sha256\n")
        return 2
    pf = pq.ParquetFile(src)
    table = pf.read_row_group(0) if pf.num_row_groups else None
    rows = table.to_pylist() if table is not None else []
    args.out.mkdir(parents=True, exist_ok=True)
    n = convert(rows, args.out, args.limit)
    (args.out / "SOURCE.json").write_text(
        json.dumps(
            {"dataset": REPO_ID, "file": src.name, "sha256": digest, "converted": n}, indent=2
        )
        + "\n",
        encoding="utf-8",
    )
    (args.out / "ATTRIBUTION.md").write_text(ATTRIBUTION, encoding="utf-8")
    sys.stdout.write(f"converted {n} trajectories into {args.out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
