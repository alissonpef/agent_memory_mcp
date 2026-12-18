"""Deterministic session schedule and feature planner for synthetic generation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from memkeep.eval.synthetic.content import REPOS, Chain, RepoSpec
from memkeep.eval.synthetic.models import (
    BASE,
    CLAUDE_VERSIONS,
    CODEX_NEW,
    CODEX_OLD,
    Rng,
    SessionPlan,
)

AGENT_COUNTS = {"claude_code": 40, "codex": 40, "gemini_cli": 40, "antigravity": 30}
_PT_LANG_PROB = 0.6
_WIN_PROB = 0.4
_BRANCH_PROB = 0.35
_MAX_CLAUDE_RESUMED = 3
_MAX_CODEX_FORKS = 5


def _populate_agent_attrs(plans: list[SessionPlan], rng: Rng) -> None:
    for repo in REPOS:
        rp = [p for p in plans if p.repo is repo]
        codex = [p for p in rp if p.agent == "codex"]
        for i, p in enumerate(codex):
            p.windows = i % 2 == 1
            p.cli_version = CODEX_NEW if i % 2 == 0 else CODEX_OLD
        for p in rp:
            if p.agent != "codex":
                p.windows = rng.random() < _WIN_PROB
            if p.agent in ("claude_code", "codex"):
                feature = [b for b in repo.branches if b != "main"]
                p.branch = rng.choice(feature) if rng.random() < _BRANCH_PROB else "main"
            else:
                p.branch = None
            if p.agent == "claude_code":
                p.cli_version = rng.choice(CLAUDE_VERSIONS)
    # Gemini: 15 legacy .json among 40
    gem = [p for p in plans if p.agent == "gemini_cli"]
    for i, p in enumerate(gem):
        p.fmt = "json" if i % 8 in (1, 4, 6) else "jsonl"


def plan_sessions(rng: Rng) -> list[SessionPlan]:
    plans: list[SessionPlan] = []
    per_repo: dict[str, list[str]] = {r.name: [] for r in REPOS}
    for agent, count in AGENT_COUNTS.items():
        for i in range(count):
            per_repo[REPOS[i % len(REPOS)].name].append(agent)
    for ri, repo in enumerate(REPOS):
        agents = per_repo[repo.name]
        order = list(range(len(agents)))
        rng.shuffle(order)
        n = len(agents)
        for slot, ai in enumerate(order):
            agent = agents[ai]
            day = 1 + (slot * 38) // n
            start = BASE + timedelta(
                days=day, hours=rng.randint(0, 8), minutes=rng.randint(0, 59), seconds=ri
            )
            sid = rng.uuid()
            if agent == "codex":
                sid = "019a" + sid[4:]
            lang = "pt" if rng.random() < _PT_LANG_PROB else "en"
            plans.append(
                SessionPlan(
                    sid=sid,
                    agent=agent,
                    repo=repo,
                    branch="main",
                    windows=False,
                    lang=lang,
                    start=start,
                )
            )
    plans.sort(key=lambda p: (p.start, p.sid))
    _populate_agent_attrs(plans, rng)
    return plans


_CLAUDE_FEATURE_SLICES: tuple[tuple[slice, str], ...] = (
    (slice(0, 8), "subagent"),
    (slice(8, 18), "rewind"),
    (slice(22, 26), "orphaned_side_file"),
    (slice(26, 28), "superseded_side_file"),
    (slice(28, 32), "memkeep_call"),
    (slice(0, 40, 3), "stale_leaf"),
    (slice(1, 40, 4), "meta"),
    (slice(2, 40, 7), "custom_title"),
)


def _assign_claude_features(plans: list[SessionPlan], rng: Rng) -> None:
    claude = [p for p in plans if p.agent == "claude_code"]
    idx = list(range(len(claude)))
    rng.shuffle(idx)
    for sl, feature in _CLAUDE_FEATURE_SLICES:
        for i in idx[sl]:
            claude[i].features.add(feature)
    for k, i in enumerate(idx[18:22]):
        claude[i].features.add("compaction")
        if k % 2 == 0:
            claude[i].features.add("compaction_missing_parent")
    # resumed sessions copy the first messages of an earlier session of the same repo
    resumed = 0
    for i in idx[32:]:
        p = claude[i]
        earlier = [
            q
            for q in claude
            if q.repo is p.repo
            and q.start < p.start
            and q.windows == p.windows
            and "resumed" not in q.features
        ]
        if earlier and resumed < _MAX_CLAUDE_RESUMED:
            p.features.add("resumed")
            p.parent_sid = earlier[-1].sid
            resumed += 1


def _assign_codex_features(plans: list[SessionPlan], rng: Rng) -> None:
    codex = [p for p in plans if p.agent == "codex"]
    cidx = list(range(len(codex)))
    rng.shuffle(cidx)
    forks = 0
    for i in cidx:
        p = codex[i]
        earlier = [
            q
            for q in codex
            if q.repo is p.repo
            and q.start < p.start
            and q.cli_version == p.cli_version
            and "fork" not in q.features
        ]
        if earlier and forks < _MAX_CODEX_FORKS and "fork" not in p.features:
            p.features.add("fork")
            p.parent_sid = earlier[-1].sid
            forks += 1
    for i in cidx[5:7]:
        codex[i].features.add("rollback")
    for i in cidx[7:9]:
        codex[i].features.add("memkeep_call")
    codex[cidx[9]].features.add("remote_with_credentials")


def _assign_gemini_features(plans: list[SessionPlan], rng: Rng) -> None:
    gem = [p for p in plans if p.agent == "gemini_cli" and p.fmt == "jsonl"]
    gidx = list(range(len(gem)))
    rng.shuffle(gidx)
    for i in gidx[:6]:
        gem[i].features.add("rewind")
    for i in gidx[6:8]:
        gem[i].features.add("remove_ids")
    for i in gidx[8:10]:
        gem[i].features.add("memkeep_call")


def assign_features(plans: list[SessionPlan], rng: Rng) -> None:
    _assign_claude_features(plans, rng)
    _assign_codex_features(plans, rng)
    _assign_gemini_features(plans, rng)


# ----------------------------------------------------------------------------- generator

Q0007_DECISION = "D-acme-003"
POISON_RE = re.compile(r"POISON-\d{2}-[0-9a-f]{8}")
Q0007_TS = datetime(2026, 11, 20, 14, 3, 0, tzinfo=UTC)


def allocate_decision_ids(repo: RepoSpec) -> list[list[str]]:
    """Sequential ids per repo; in acme the vector-store chain is 001 -> 003 (Q-0007 of the PRD)."""
    counter = 0
    reserved: list[int] = []
    out: list[list[str]] = []
    for chain in repo.chains:
        special = repo.prefix == "acme" and chain.topic == "vector-store"
        ids = []
        for k in range(len(chain.items)):
            if special and k == 1:
                counter += 1
                reserved.append(counter)
            if reserved and not special:
                n = reserved.pop(0)
            else:
                counter += 1
                n = counter
            ids.append(f"D-{repo.prefix}-{n:03d}")
        out.append(ids)
    if reserved:
        raise RuntimeError(f"unused reserved decision ids in {repo.name}")
    return out


MAX_DECISIONS_PER_SESSION = 2


@dataclass(frozen=True)
class DecisionTarget:
    repo: RepoSpec
    chain: Chain
    chain_len: int
    k: int
    q0007: bool
    prev_agent: str | None
    prev_idx: int


def pick_decision_session(
    rp: list[SessionPlan], target_info: DecisionTarget, used: dict[str, int]
) -> tuple[int, SessionPlan] | None:
    n = len(rp)
    start = (
        int(
            (target_info.k + 1 + target_info.repo.chains.index(target_info.chain) * 0.37)
            * n
            / (target_info.chain_len + 1.4)
        )
        % n
    )
    start = max(start, target_info.prev_idx + 1)
    for j in list(range(start, n)) + list(range(target_info.prev_idx + 1, start)):
        p = rp[j]
        if j <= target_info.prev_idx:
            continue
        if (
            target_info.prev_agent
            and p.agent == target_info.prev_agent
            and target_info.chain_len > 1
        ):
            continue
        if target_info.chain.branch:
            if p.agent == "gemini_cli" or p.branch != target_info.chain.branch:
                continue
        elif p.branch not in ("main", None):
            continue
        if used.get(p.sid, 0) >= MAX_DECISIONS_PER_SESSION:
            continue
        if (
            target_info.q0007
            and target_info.k == 1
            and (p.agent != "codex" or "fork" in p.features)
        ):
            continue
        return j, p
    return None
