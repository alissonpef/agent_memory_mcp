"""Deterministic synthetic dataset generator (no LLM, no network).

    uv run python -m memkeep.eval.synthetic --seed 20261213 --out datasets/synthetic/v1

Builds fictional transcripts for 6 repositories in the native formats of Claude Code, Codex,
Gemini CLI (JSONL + legacy JSON) and Antigravity, plus golden queries/decisions, planted fake
secrets (placeholders only), negatives and poison tokens. Same seed ⇒ byte-identical output
(SQLite files are compared by a logical hash in MANIFEST.json).
"""

from __future__ import annotations

import json
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from memkeep.eval.synthetic.content import RepoSpec

GENERATOR_VERSION = "1.0.0"
DATASET_VERSION = "v1"
BASE = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
CLAUDE_VERSIONS = ("2.1.326", "2.1.331", "2.1.335", "2.1.339")
CODEX_NEW, CODEX_OLD = "0.130.0", "0.110.0"
REMOTE = "https://github.com/acme-org/{name}.git"
REMOTE_SECRET = ("github_pat", 142)


# ----------------------------------------------------------------------------- abstract model


@dataclass
class ATool:
    kind: str  # read | edit | write | shell | todo | memkeep | web | agent
    args: dict[str, Any]
    result: str
    exit_code: int | None = None
    result_key: str | None = None


@dataclass
class AMsg:
    role: str  # user | assistant
    text: str = ""
    thinking: str | None = None
    tools: list[ATool] = field(default_factory=list)
    key: str | None = None
    meta: bool = False
    summary: bool = False
    pin_ts: datetime | None = None  # exact timestamp (Q-0007 evidence)


@dataclass
class Turn:
    msgs: list[AMsg]
    ts: datetime


@dataclass
class SessionPlan:
    sid: str
    agent: str
    repo: RepoSpec
    branch: str | None
    windows: bool
    lang: str
    start: datetime
    turns: list[Turn] = field(default_factory=list)
    features: set[str] = field(default_factory=set)
    discarded: dict[int, list[Turn]] = field(default_factory=dict)  # before turn index
    fmt: str = "jsonl"
    cli_version: str = ""
    title: str = ""
    parent_sid: str | None = None
    fork_k: int = 0

    @property
    def cwd(self) -> str:
        if self.windows:
            return f"C:\\Users\\dev\\work\\{self.repo.name}"
        return f"/home/dev/work/{self.repo.name}"


# ----------------------------------------------------------------------------- helpers


class Rng:
    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)  # noqa: S311  # deterministic seeded PRNG

    def uuid(self) -> str:
        return str(uuid.UUID(int=self.r.getrandbits(128), version=4))

    def hex(self, n: int) -> str:
        return "".join(self.r.choice("0123456789abcdef") for _ in range(n))

    def alnum(self, n: int) -> str:
        abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        return "".join(self.r.choice(abc) for _ in range(n))

    def choice(self, seq: Any) -> Any:
        return self.r.choice(seq)

    def randint(self, a: int, b: int) -> int:
        return self.r.randint(a, b)

    def random(self) -> float:
        return self.r.random()

    def shuffle(self, seq: list[Any]) -> None:
        self.r.shuffle(seq)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def t(lang: str, pt: str, en: str) -> str:
    return pt if lang == "pt" else en
