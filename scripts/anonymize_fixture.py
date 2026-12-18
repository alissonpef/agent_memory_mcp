"""Anonymize a Claude Code JSONL session into a contract fixture.

Every free-text string becomes deterministic lorem ipsum of similar length; the structure is
kept: line types, uuids, ``parentUuid``/``logicalParentUuid``/``leafUuid``, ``sessionId``,
timestamps, versions, booleans, numbers, content block types and tool names. Paths, branch
names, tool inputs and outputs, titles and prompts are all replaced.

Usage (real data stays in an ignored folder until reviewed by the user)::

    uv run python scripts/anonymize_fixture.py SRC.jsonl --out .local/real_samples/rewind.jsonl

Review the output by hand before moving it into ``tests/contract/claude_code/2.1.x/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

# keys whose string values are structural and safe to keep verbatim
KEEP_KEYS = frozenset(
    {
        "type",
        "subtype",
        "uuid",
        "parentUuid",
        "logicalParentUuid",
        "leafUuid",
        "messageUuid",
        "sessionId",
        "parentSessionId",
        "parentLastUuid",
        "timestamp",
        "version",
        "role",
        "userType",
        "id",
        "tool_use_id",
        "requestId",
        "stop_reason",
        "model",
        "level",
        "permissionMode",
        "entrypoint",
        "trigger",
        "agentId",
        "promptId",
        "sourceToolUseID",
        "sourceToolAssistantUUID",
        "media_type",
        "mode",
    }
)
# keys whose values are replaced by fixed neutral strings
FIXED = {
    "cwd": "/home/dev/work/project",
    "gitBranch": "main",
    "slug": "fixture-session",
}
SAFE_KEY_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$-]{0,40}$")
TOOL_NAME_RE = re.compile(r"^(mcp__[a-z0-9_-]+__[A-Za-z0-9_-]+|[A-Z][A-Za-z]+)$")
LOREM = [
    "lorem",
    "ipsum",
    "dolor",
    "sit",
    "amet",
    "consectetur",
    "adipiscing",
    "elit",
    "sed",
    "do",
    "eiusmod",
    "tempor",
    "incididunt",
    "ut",
    "labore",
    "et",
    "dolore",
    "magna",
    "aliqua",
    "ut",
    "enim",
    "ad",
    "minim",
    "veniam",
    "quis",
    "nostrud",
    "exercitation",
    "ullamco",
]


def lorem(seed: str, length: int) -> str:
    """Deterministic lorem text of roughly ``length`` characters (min one word)."""
    h = int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big")
    words: list[str] = []
    size = 0
    i = h
    while size < max(length, 1):
        w = LOREM[i % len(LOREM)]
        words.append(w)
        size += len(w) + 1
        i = i // 7 + 31 * len(words)
    return " ".join(words)[: max(length, 5)].rstrip()


def anonymize(obj: Any, key: str | None = None, path: str = "") -> Any:
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k_raw, v in obj.items():
            k = (
                k_raw
                if SAFE_KEY_RE.match(k_raw)
                else "k_" + hashlib.sha256(k_raw.encode()).hexdigest()[:8]
            )
            if k == "name" and isinstance(v, str) and TOOL_NAME_RE.match(v):
                out[k] = v
            else:
                out[k] = anonymize(v, k, f"{path}.{k}")
        return out
    if isinstance(obj, list):
        return [anonymize(v, key, f"{path}[{i}]") for i, v in enumerate(obj)]
    if isinstance(obj, str):
        if key in KEEP_KEYS:
            return obj
        if key in FIXED:
            return FIXED[key]
        return lorem(f"{path}:{obj}", min(len(obj), 400))
    return obj


def anonymize_file(src: Path, dst: Path) -> int:
    lines = src.read_text(encoding="utf-8").splitlines()
    out = []
    for n, line in enumerate(lines):
        if not line.strip():
            continue
        out.append(
            json.dumps(
                anonymize(json.loads(line), None, f"L{n}"),
                ensure_ascii=False,
                separators=(",", ":"),
            )
        )
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(out) + "\n", encoding="utf-8")
    return len(out)


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("src", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    n = anonymize_file(args.src, args.out)
    print(json.dumps({"lines": n, "out": args.out.as_posix()}))


if __name__ == "__main__":
    main()
