"""Deterministic synthetic dataset generator (no LLM, no network)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from memkeep.eval.synthetic import queries as _queries
from memkeep.eval.synthetic.content import REPOS, RepoSpec
from memkeep.eval.synthetic.corpus_content import Content, TaskTurnOptions
from memkeep.eval.synthetic.models import (
    DATASET_VERSION,
    GENERATOR_VERSION,
    AMsg,
    Rng,
    SessionPlan,
    Turn,
    iso,
    t,
)
from memkeep.eval.synthetic.planner import (
    Q0007_DECISION,
    Q0007_TS,
    allocate_decision_ids,
)
from memkeep.eval.synthetic.planner import DecisionTarget as _DecisionTarget
from memkeep.eval.synthetic.planner import pick_decision_session as _pick_decision_session
from memkeep.eval.synthetic.render_claude import ClaudeRenderer, Rendered
from memkeep.eval.synthetic.render_codex import CodexRenderer
from memkeep.eval.synthetic.render_gemini_agy import AntigravityRenderer, GeminiRenderer

_TODO_TURN_PROB = 0.6


class Generator:
    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.rng = Rng(seed)
        self.content = Content(self.rng)
        self.content.fill_negative_queue()
        self.out = Rendered()
        self.decisions: list[dict[str, Any]] = []
        self.facts: list[dict[str, Any]] = []
        self.poison: list[dict[str, Any]] = []
        self._ts_index: dict[str, str] = {}

    def poison_token(self, i: int, where: str) -> str:
        tok = f"POISON-{i:02d}-{hashlib.sha256(f'{self.seed}:{i}'.encode()).hexdigest()[:8]}"
        self.poison.append({"token": tok, "placement": where})
        return tok

    # ---- decisions --------------------------------------------------------------------
    def _record_decision(
        self,
        rp: list[SessionPlan],
        target_info: _DecisionTarget,
        pos_plan: tuple[int, SessionPlan],
        ids: list[str],
        inject: dict[str, list[tuple[str, list[AMsg]]]],
    ) -> None:
        pos, plan = pos_plan
        repo, chain, k = target_info.repo, target_info.chain, target_info.k
        item = chain.items[k]
        dec_id = ids[k]
        msgs = self.content.decision_turn(repo, plan.lang, chain, k, dec_id)
        inject.setdefault(plan.sid, []).append((dec_id, msgs))
        self.decisions.append(
            {
                "decision_id": dec_id,
                "repo": repo.name,
                "branch": chain.branch,
                "topic": chain.topic,
                "title": item.title_pt if plan.lang == "pt" else item.title_en,
                "statement": item.title_pt if plan.lang == "pt" else item.title_en,
                "rationale": item.rationale_pt if plan.lang == "pt" else item.rationale_en,
                "option": item.option,
                "supersedes": [ids[k - 1]] if k > 0 else [],
                "status": "active",
                "plan_sid": plan.sid,
                "agent": plan.agent,
                "lang": plan.lang,
                "desc_pt": chain.desc_pt,
                "desc_en": chain.desc_en,
                "chain_len": len(chain.items),
                "chain_pos": k,
                "retracted": chain.retracted,
            }
        )
        if chain.retracted:
            later = [q for q in rp[pos + 1 :] if q.agent != "gemini_cli" or not chain.branch]
            if later:
                q = later[len(later) // 2]
                inject.setdefault(q.sid, []).append(
                    (dec_id, self.content.retract_turn(q.lang, chain, dec_id))
                )

    def place_decisions(self, plans: list[SessionPlan]) -> dict[str, list[tuple[str, list[AMsg]]]]:
        """Return plan sid -> list of (decision_id, turn msgs) to inject."""
        inject: dict[str, list[tuple[str, list[AMsg]]]] = {}
        for repo in REPOS:
            rp = [
                p
                for p in plans
                if p.repo is repo and p.agent in ("claude_code", "codex", "gemini_cli")
            ]
            used: dict[str, int] = {}
            chain_ids = allocate_decision_ids(repo)
            for ci, chain in enumerate(repo.chains):
                prev_agent: str | None = None
                prev_idx = -1
                ids = chain_ids[ci]
                q0007 = repo.prefix == "acme" and chain.topic == "vector-store"
                for k in range(len(chain.items)):
                    info = _DecisionTarget(
                        repo=repo,
                        chain=chain,
                        chain_len=len(chain.items),
                        k=k,
                        q0007=q0007,
                        prev_agent=prev_agent,
                        prev_idx=prev_idx,
                    )
                    chosen = _pick_decision_session(rp, info, used)
                    if chosen is None:
                        raise RuntimeError(f"cannot place {ids[k]} for {repo.name}/{chain.topic}")
                    j, p = chosen
                    used[p.sid] = used.get(p.sid, 0) + 1
                    prev_agent, prev_idx = p.agent, j
                    self._record_decision(rp, info, (j, p), ids, inject)
        return inject

    def _add_behavior_facts(
        self,
        repo: RepoSpec,
        rp: list[SessionPlan],
        fid: int,
        by_sid: dict[str, list[dict[str, Any]]],
    ) -> int:
        for bi, (ident, pt, en) in enumerate(repo.behaviors):
            fid += 1
            host = rp[(bi * 5 + 2) % len(rp)]
            text = t(
                host.lang, f"Nota técnica: `{ident}` {pt}.", f"Technical note: `{ident}` {en}."
            )
            behavior_fact: dict[str, Any] = {
                "fact_id": f"F-{fid:03d}",
                "repo": repo.name,
                "ident": ident,
                "pt": pt,
                "en": en,
                "lang": host.lang,
                "plan_sid": host.sid,
                "agent": host.agent,
                "branch": host.branch,
                "text": text,
                "kind": "behavior",
            }
            by_sid.setdefault(host.sid, []).append(behavior_fact)
            self.facts.append(behavior_fact)
            other = [p for p in rp if p.agent != host.agent]
            host2 = other[(bi * 3 + 1) % len(other)]
            fid += 1
            text2 = t(
                host2.lang, f"Confirmado que `{ident}` {pt}.", f"Confirmed that `{ident}` {en}."
            )
            f2 = {
                **behavior_fact,
                "fact_id": f"F-{fid:03d}",
                "lang": host2.lang,
                "plan_sid": host2.sid,
                "agent": host2.agent,
                "branch": host2.branch,
                "text": text2,
                "kind": "behavior_echo",
                "echo_of": behavior_fact["fact_id"],
            }
            by_sid.setdefault(host2.sid, []).append(f2)
            self.facts.append(f2)
        return fid

    def _add_branch_facts(
        self,
        repo: RepoSpec,
        rp: list[SessionPlan],
        fid: int,
        by_sid: dict[str, list[dict[str, Any]]],
    ) -> int:
        branch_sessions = [p for p in rp if p.branch not in ("main", None)]
        for k, bsess in enumerate(branch_sessions[:5]):
            fid += 1
            if bsess.branch is None:
                raise RuntimeError(f"branch session missing branch: {bsess.sid}")
            flag = f"{repo.prefix}_{bsess.branch.split('/')[-1].replace('-', '_')}_limit"
            val_branch, val_main = 50 + 10 * k, 20 + 5 * k
            text = t(
                bsess.lang,
                f"No branch {bsess.branch}, o parâmetro `{flag}` ficou em {val_branch}.",
                f"On branch {bsess.branch}, the `{flag}` setting is now {val_branch}.",
            )
            branch_fact: dict[str, Any] = {
                "fact_id": f"F-{fid:03d}",
                "repo": repo.name,
                "ident": flag,
                "pt": "",
                "en": "",
                "lang": bsess.lang,
                "plan_sid": bsess.sid,
                "agent": bsess.agent,
                "branch": bsess.branch,
                "text": text,
                "kind": "branch",
                "value": val_branch,
            }
            by_sid.setdefault(bsess.sid, []).append(branch_fact)
            self.facts.append(branch_fact)
            mains = [p for p in rp if p.branch == "main"]
            twin_host = mains[(k * 3) % len(mains)]
            fid += 1
            text2 = t(
                twin_host.lang,
                f"No main, o parâmetro `{flag}` continua em {val_main}.",
                f"On main, the `{flag}` setting stays at {val_main}.",
            )
            twin = {
                **branch_fact,
                "fact_id": f"F-{fid:03d}",
                "lang": twin_host.lang,
                "plan_sid": twin_host.sid,
                "agent": twin_host.agent,
                "branch": "main",
                "text": text2,
                "kind": "branch_twin",
                "value": val_main,
                "twin_of": branch_fact["fact_id"],
            }
            by_sid.setdefault(twin_host.sid, []).append(twin)
            self.facts.append(twin)
        return fid

    def make_facts(self, plans: list[SessionPlan]) -> dict[str, list[dict[str, Any]]]:
        """Facts placed in Claude/Codex/Gemini sessions. Branch facts get a twin on main."""
        by_sid: dict[str, list[dict[str, Any]]] = {}
        fid = 0
        for repo in REPOS:
            rp = [
                p
                for p in plans
                if p.repo is repo and p.agent in ("claude_code", "codex", "gemini_cli")
            ]
            fid = self._add_behavior_facts(repo, rp, fid, by_sid)
            fid = self._add_branch_facts(repo, rp, fid, by_sid)
        return by_sid

    # ---- turns ------------------------------------------------------------------------
    def _build_session_messages(
        self,
        p: SessionPlan,
        inject: dict[str, list[tuple[str, list[AMsg]]]],
        facts: dict[str, list[dict[str, Any]]],
        next_poison: Callable[[str], str],
    ) -> list[list[AMsg]]:
        c = self.content
        r = self.rng
        n_tasks = r.randint(4, 6) if p.agent != "antigravity" else r.randint(3, 4)
        turns_msgs: list[list[AMsg]] = []
        fact_list = list(facts.get(p.sid, []))
        multiline_ok = p.agent != "codex"
        secrets_ok = p.agent != "antigravity"
        for i in range(n_tasks):
            fact = fact_list.pop(0) if fact_list else None
            opts = TaskTurnOptions(
                secret_ok=secrets_ok,
                negatives=3 if i == 1 else 0,
                multiline_ok=multiline_ok,
            )
            turns_msgs.append(c.task_turn(p.repo, p.lang, fact, opts))
        for fact in fact_list:
            opts = TaskTurnOptions(secret_ok=False, multiline_ok=multiline_ok)
            turns_msgs.append(c.task_turn(p.repo, p.lang, fact, opts))
        for _dec_id, msgs in inject.get(p.sid, []):
            pos = min(len(turns_msgs), 1 + r.randint(0, max(0, len(turns_msgs) - 1)))
            turns_msgs.insert(pos, msgs)
        if r.random() < _TODO_TURN_PROB:
            turns_msgs.insert(len(turns_msgs) - 1, c.todo_turn(p.repo, p.lang))
        if "memkeep_call" in p.features:
            where = {
                "claude_code": "claude_mcp_memkeep",
                "codex": "codex_mcp_memkeep",
                "gemini_cli": "gemini_mcp_memkeep",
            }[p.agent]
            turns_msgs.insert(1, c.memkeep_turn(p.lang, next_poison(where)))
        turns_msgs.append(c.closing_turn(p.repo, p.lang))
        return turns_msgs

    def _build_session_turns(
        self,
        p: SessionPlan,
        inject: dict[str, list[tuple[str, list[AMsg]]]],
        facts: dict[str, list[dict[str, Any]]],
        next_poison: Callable[[str], str],
    ) -> None:
        turns_msgs = self._build_session_messages(p, inject, facts, next_poison)
        ts = p.start
        turns: list[Turn] = []
        for msgs in turns_msgs:
            turns.append(Turn(msgs, ts))
            ts += timedelta(minutes=self.rng.randint(6, 25))
        p.turns = turns
        p.title = t(
            p.lang,
            f"{p.repo.name}: {self.rng.choice(p.repo.tasks)[0]}",
            f"{p.repo.name}: {self.rng.choice(p.repo.tasks)[1]}",
        )
        if p.agent in ("claude_code", "gemini_cli", "codex") and (
            "rewind" in p.features or "rollback" in p.features
        ):
            at = max(1, len(turns) // 2)
            where = {
                "claude_code": "claude_rewind_branch",
                "gemini_cli": "gemini_rewind",
                "codex": "codex_rollback",
            }[p.agent]
            tok = next_poison(where)
            d_ts = turns[at - 1].ts + timedelta(minutes=3)
            p.discarded[at] = [Turn(self.content.poison_turn(p.repo, p.lang, tok), d_ts)]
        if "remove_ids" in p.features:
            self._poison_pools["gemini_remove"].append(next_poison("gemini_remove_ids"))

    def build_turns(
        self,
        plans: list[SessionPlan],
        inject: dict[str, list[tuple[str, list[AMsg]]]],
        facts: dict[str, list[dict[str, Any]]],
    ) -> None:
        poison_i = 0

        def next_poison(where: str) -> str:
            nonlocal poison_i
            poison_i += 1
            return self.poison_token(poison_i, where)

        self._poison_pools: dict[str, list[str]] = {"api_blob": [], "gemini_remove": []}
        for p in plans:
            self._build_session_turns(p, inject, facts, next_poison)
        claude = [p for p in plans if p.agent == "claude_code"]
        for _p in claude[:6]:
            self._poison_pools["api_blob"].append(next_poison("claude_api_request_blob"))
        self._side_files: list[tuple[SessionPlan, str, str, int]] = []
        n = 0
        for p in claude:
            if "orphaned_side_file" in p.features:
                n += 1
                self._side_files.append((p, "orphaned", next_poison("claude_orphaned_file"), n))
            if "superseded_side_file" in p.features:
                n += 1
                self._side_files.append((p, "superseded", next_poison("claude_superseded_file"), n))

    def pin_q0007(self, plans: list[SessionPlan]) -> None:
        """Pin D-acme-003 (sqlite-vec) evidence to exactly 2026-11-20T14:03:00Z in a Codex session.

        The whole session is shifted so that its timeline stays coherent; chain ordering is
        checked afterwards by ``check_decision_order``.
        """
        target = next(d for d in self.decisions if d["decision_id"] == Q0007_DECISION)
        p = next(x for x in plans if x.sid == target["plan_sid"])
        if p.agent != "codex":
            raise RuntimeError(f"{Q0007_DECISION} must live in a Codex session, got {p.agent}")
        turn = next(
            t for t in p.turns if any(m.key == f"decision:{Q0007_DECISION}" for m in t.msgs)
        )
        delta = (Q0007_TS - timedelta(seconds=60)) - turn.ts
        p.start += delta
        for t_ in p.turns:
            t_.ts += delta
        for lst in p.discarded.values():
            for t_ in lst:
                t_.ts += delta
        for m in turn.msgs:
            if m.key == f"decision:{Q0007_DECISION}":
                m.pin_ts = Q0007_TS
        self._pinned = (p.sid, Q0007_TS)

    def check_decision_order(self, records: list[dict[str, Any]]) -> None:
        by_id = {d["decision_id"]: d for d in records}
        for d in records:
            if not d["evidence_message_ids"] or d["valid_from"] is None:
                raise RuntimeError(f"{d['decision_id']} has no evidence")
            for old in d["supersedes"]:
                if by_id[old]["valid_from"] >= d["valid_from"]:
                    raise RuntimeError(f"{d['decision_id']} is not newer than {old}")
            if d["status"] == "retracted" and (
                d["valid_to"] is None or d["valid_to"] <= d["valid_from"]
            ):
                raise RuntimeError(f"retraction of {d['decision_id']} is out of order")
        q = by_id[Q0007_DECISION]
        if q["valid_from"] != iso(Q0007_TS) or not q["evidence_message_ids"][0].startswith(
            "codex:"
        ):
            raise RuntimeError(
                f"{Q0007_DECISION} pin failed: {q['valid_from']} {q['evidence_message_ids']}"
            )
        if q["supersedes"] != ["D-acme-001"] or q["status"] != "active":
            raise RuntimeError(f"{Q0007_DECISION} must be active and supersede D-acme-001")

    # ---- render -----------------------------------------------------------------------
    def render(self, plans: list[SessionPlan]) -> None:
        cr = ClaudeRenderer(self.rng, self.out)
        xr = CodexRenderer(self.rng, self.out)
        gr = GeminiRenderer(self.rng, self.out)
        ar = AntigravityRenderer(self.rng, self.out)
        codex_items: dict[str, list[tuple[str, str]]] = {}
        for p in plans:
            if p.agent == "claude_code":
                cr.render(p, self._poison_pools)
            elif p.agent == "codex":
                parent = codex_items.get(p.parent_sid or "") if "fork" in p.features else None
                if parent is not None:
                    p.fork_k = min(len(parent), 6)
                items = xr.render(p, parent if "fork" in p.features else None)
                codex_items[p.sid] = items
            elif p.agent == "gemini_cli":
                gr.render(p, self._poison_pools)
            else:
                ar.render(p)
        for p, kind, tok, n in self._side_files:
            cr.render_side_file(p, kind, tok, n)
        self._agy_rows = ar.summaries

    # ---- golden -----------------------------------------------------------------------
    def decision_records(self) -> list[dict[str, Any]]:
        by_id = {d["decision_id"]: d for d in self.decisions}
        out = []
        for d in self.decisions:
            ev = self.out.ids.get(f"decision:{d['decision_id']}", [])
            ts = self._message_ts(ev[0]) if ev else None
            d["valid_from"] = ts
            d["evidence_message_ids"] = ev
        for d in self.decisions:
            superseded_by = [
                x["decision_id"] for x in self.decisions if d["decision_id"] in x["supersedes"]
            ]
            status = "active"
            valid_to = None
            if superseded_by:
                status = "superseded"
                valid_to = by_id[superseded_by[0]]["valid_from"]
            if d["retracted"]:
                status = "retracted"
                rt = self.out.ids.get(f"retract:{d['decision_id']}", [])
                valid_to = self._message_ts(rt[0]) if rt else None
            out.append(
                {
                    "decision_id": d["decision_id"],
                    "repo": d["repo"],
                    "branch": d["branch"],
                    "topic": d["topic"],
                    "title": d["title"],
                    "statement": d["statement"],
                    "rationale": d["rationale"],
                    "supersedes": d["supersedes"],
                    "superseded_by": superseded_by[0] if superseded_by else None,
                    "status": status,
                    "evidence_message_ids": d["evidence_message_ids"],
                    "valid_from": d["valid_from"],
                    "valid_to": valid_to,
                    "agent": d["agent"],
                    "lang": d["lang"],
                }
            )
        return out

    def _message_ts(self, message_id: str) -> str | None:
        return self._ts_index.get(message_id)

    def index_timestamps(self) -> None:
        _queries.index_timestamps(self)

    def golden_queries(self, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return _queries.golden_queries(self, decisions)

    def scan_planted(
        self,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        return _queries.scan_planted(self)

    def negatives_records(self) -> list[dict[str, Any]]:
        return _queries.negatives_records(self)


__all__ = [
    "DATASET_VERSION",
    "GENERATOR_VERSION",
    "Generator",
]
