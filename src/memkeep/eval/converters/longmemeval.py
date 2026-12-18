"""LongMemEval -> Claude-style transcripts + golden queries (PRD 3.4, benchmark secondary).

Only the *knowledge-update* and *abstention* questions are converted: "a new fact replaces an old
one" is what ``memkeep`` is built for. Nothing is versioned: the file is downloaded from Hugging
Face (``xiaowu0162/longmemeval-cleaned``), its SHA-256 is printed and recorded in
``SOURCE.json`` (pass ``--expect-sha256`` to pin it), and the output goes to ``.local/external``.

    uv run python -m memkeep.eval.converters.longmemeval --variant oracle --limit 20
    uv run memkeep ingest --homes .local/external/longmemeval/homes --data-dir .local/lme-data

Each question becomes one repo ``lme-<question_id>`` whose sessions are the haystack sessions;
``queries.jsonl`` follows the golden query format (``relevant_message_ids`` are the turns marked
``has_answer`` in the evidence sessions).

LongMemEval is MIT licensed (https://github.com/xiaowu0162/LongMemEval); the dataset license is
not declared separately, so the data stays local and is never redistributed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from huggingface_hub import hf_hub_download

from memkeep.eval.converters.claude_writer import SessionSpec, det_uuid, sha256_file, write_session

REPO_ID = "xiaowu0162/longmemeval-cleaned"
FILES = {
    "s": "longmemeval_s_cleaned.json",
    "m": "longmemeval_m_cleaned.json",
    "oracle": "longmemeval_oracle.json",
}
DEFAULT_TYPES = ("knowledge-update", "abstention")


def parse_date(text: str | None) -> datetime:
    """LongMemEval dates look like ``2023/05/20 (Sat) 02:21``."""
    if text:
        try:
            return datetime.strptime(
                text.split(" (")[0] + " " + text.split(") ")[-1], "%Y/%m/%d %H:%M"
            ).replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime(2023, 1, 1, tzinfo=UTC)


def wanted(item: dict[str, Any], types: tuple[str, ...]) -> str | None:
    """The golden type of a question, or ``None`` if it is not converted."""
    if "abstention" in types and str(item["question_id"]).endswith("_abs"):
        return "abstention"
    if "knowledge-update" in types and item.get("question_type") == "knowledge-update":
        return "knowledge_update"
    return None


def convert(
    data: list[dict[str, Any]], out: Path, types: tuple[str, ...], limit: int | None
) -> int:
    queries: list[dict[str, Any]] = []
    done = 0
    for item in data:
        kind = wanted(item, types)
        if kind is None:
            continue
        qid = str(item["question_id"])
        repo = f"lme-{qid}"
        cwd = f"/lme/{repo}"
        evidence_sessions = set(item.get("answer_session_ids") or [])
        relevant: list[str] = []
        sessions = item["haystack_sessions"]
        session_ids = item["haystack_session_ids"]
        dates = item.get("haystack_dates") or [None] * len(sessions)
        for sid_native, turns, date in zip(session_ids, sessions, dates, strict=False):
            session = det_uuid("lme", qid, str(sid_native))
            written = write_session(
                out,
                SessionSpec(
                    cwd=cwd,
                    session=session,
                    turns=[(t["role"], t["content"]) for t in turns if t.get("content")],
                    start=parse_date(date),
                ),
            )
            if sid_native in evidence_sessions:
                marked = [
                    mid
                    for (role, mid, _), t in zip(
                        written, [x for x in turns if x.get("content")], strict=False
                    )
                    if t.get("has_answer")
                ]
                relevant += marked or [mid for _, mid, _ in written]
        queries.append(
            {
                "qid": f"LME-{qid}",
                "type": kind,
                "query": item["question"],
                "lang": "en",
                "filters": {"repo": repo, "branch": None},
                "relevant_message_ids": [] if kind == "abstention" else relevant,
                "expected_decision_id": None,
                "must_not_rank_above": [],
                "expected_answer": None if kind == "abstention" else str(item.get("answer")),
                "must_not_contain": [],
            }
        )
        done += 1
        if limit and done >= limit:
            break
    (out / "queries.jsonl").write_text(
        "\n".join(json.dumps(q, ensure_ascii=False) for q in queries) + "\n", encoding="utf-8"
    )
    return done


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--variant", choices=sorted(FILES), default="s")
    ap.add_argument("--input", type=Path, help="Use this JSON instead of downloading.")
    ap.add_argument("--out", type=Path, default=Path(".local/external/longmemeval"))
    ap.add_argument("--types", default=",".join(DEFAULT_TYPES))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--expect-sha256", help="Fail if the source file hash differs.")
    args = ap.parse_args(argv)

    src = args.input
    if src is None:
        src = Path(hf_hub_download(REPO_ID, FILES[args.variant], repo_type="dataset"))
    digest = sha256_file(src)
    sys.stdout.write(f"source: {src.name} sha256={digest}\n")
    if args.expect_sha256 and args.expect_sha256.lower() != digest:
        sys.stderr.write("error: sha256 differs from --expect-sha256\n")
        return 2
    data = json.loads(src.read_text(encoding="utf-8"))
    types = tuple(t.strip() for t in args.types.split(",") if t.strip())
    args.out.mkdir(parents=True, exist_ok=True)
    n = convert(data, args.out, types, args.limit)
    (args.out / "SOURCE.json").write_text(
        json.dumps(
            {
                "dataset": REPO_ID,
                "file": src.name,
                "sha256": digest,
                "questions": n,
                "types": types,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    sys.stdout.write(f"converted {n} questions into {args.out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
