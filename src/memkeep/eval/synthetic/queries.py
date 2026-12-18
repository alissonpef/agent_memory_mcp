"""Timestamp indexing, golden queries, and secret/negative scanning."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

from memkeep.eval.datasets import PLACEHOLDER_RE, secret_material
from memkeep.eval.synthetic.content import ABSTENTION_QUERIES
from memkeep.eval.synthetic.corpus_content import Content
from memkeep.eval.synthetic.models import t
from memkeep.eval.synthetic.planner import POISON_RE

if TYPE_CHECKING:
    from memkeep.eval.synthetic.generator import Generator

_MIN_CHAIN_LEN = 2


def _index_jsonl_file(path: str, text: str, idx: dict[str, str]) -> None:
    sid = None
    for ln in text.splitlines():
        obj = json.loads(ln)
        if "/.claude/" in path and obj.get("uuid"):
            idx[f"claude_code:{obj['sessionId']}:{obj['uuid']}"] = obj["timestamp"]
        elif "/.codex/" in path:
            if obj["type"] == "session_meta":
                sid = obj["payload"]["id"]
        elif ".gemini/tmp/" in path:
            if "sessionId" in obj and "projectHash" in obj:
                sid = obj["sessionId"]
            elif isinstance(obj.get("id"), str) and "timestamp" in obj:
                idx[f"gemini_cli:{sid}:{obj['id']}"] = obj["timestamp"]
    if "/.codex/" in path:
        for i, ln in enumerate(text.splitlines()):
            obj = json.loads(ln)
            o = obj.get("ordinal", i)
            idx[f"codex:{sid}:item-{o}"] = obj["timestamp"]


def index_timestamps(gen: Generator) -> None:
    """Map message ids to timestamps by re-reading rendered files (keeps renderers simple)."""
    idx: dict[str, str] = {}
    for path, data in gen.out.files.items():
        if path.endswith(".db"):
            continue
        text = data.decode()
        if path.endswith(".json"):
            doc = json.loads(text)
            for m in doc.get("messages", []):
                idx[f"gemini_cli:{doc['sessionId']}:{m['id']}"] = m["timestamp"]
        else:
            _index_jsonl_file(path, text, idx)
    gen._ts_index = idx


def _build_chain_queries(
    chains: dict[tuple[str, str], list[dict[str, Any]]],
    meta: dict[str, dict[str, Any]],
    desc: Callable[[dict[str, Any], str], str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    cvo: list[dict[str, Any]] = []
    temporal: list[dict[str, Any]] = []
    for (_repo, _topic), ds in sorted(chains.items()):
        if len(ds) < _MIN_CHAIN_LEN:
            continue
        cur = next(d for d in ds if d["status"] == "active")
        olds = [d["decision_id"] for d in ds if d is not cur]
        for lang in ("pt", "en"):
            query = t(
                lang,
                f"qual {desc(cur, lang)} o {cur['repo']} usa hoje?",
                f"what {desc(cur, lang)} does {cur['repo']} use now?",
            )
            cvo.append(
                {
                    "type": "current_vs_old",
                    "query": query,
                    "lang": lang,
                    "filters": {"repo": cur["repo"], "branch": None},
                    "relevant_message_ids": cur["evidence_message_ids"],
                    "expected_decision_id": cur["decision_id"],
                    "must_not_rank_above": olds,
                    "expected_answer": meta[cur["decision_id"]]["option"],
                }
            )
        for k in range(1, len(ds)):
            old, new = ds[k - 1], ds[k]
            lang = "pt" if (len(temporal) % 2 == 0) else "en"
            opt_new = meta[new["decision_id"]]["option"]
            query = t(
                lang,
                f"o que o {old['repo']} usava como {desc(old, lang)} antes do {opt_new}?",
                f"what did {old['repo']} use as {desc(old, lang)} before {opt_new}?",
            )
            temporal.append(
                {
                    "type": "temporal",
                    "query": query,
                    "lang": lang,
                    "filters": {"repo": old["repo"], "branch": None},
                    "relevant_message_ids": old["evidence_message_ids"],
                    "expected_decision_id": None,
                    "must_not_rank_above": [],
                    "expected_answer": meta[old["decision_id"]]["option"],
                }
            )
    return cvo, temporal


def _build_branch_queries(
    gen: Generator,
    decisions: list[dict[str, Any]],
    meta: dict[str, dict[str, Any]],
    desc: Callable[[dict[str, Any], str], str],
) -> list[dict[str, Any]]:
    branch_q: list[dict[str, Any]] = []
    for f in gen.facts:
        if f["kind"] != "branch":
            continue
        lang = f["lang"]
        query = t(
            lang,
            f"qual o valor de {f['ident']} no {f['repo']}?",
            f"what is the value of {f['ident']} in {f['repo']}?",
        )
        branch_q.append(
            {
                "type": "branch_filtered",
                "query": query,
                "lang": lang,
                "filters": {"repo": f["repo"], "branch": f["branch"]},
                "relevant_message_ids": gen.out.ids.get(f"fact:{f['fact_id']}", []),
                "expected_decision_id": None,
                "must_not_rank_above": [],
                "expected_answer": str(f["value"]),
            }
        )
    for d in decisions:
        if not d["branch"]:
            continue
        lang = d["lang"]
        branch_q.append(
            {
                "type": "branch_filtered",
                "query": t(
                    lang,
                    f"{desc(d, lang)} no branch {d['branch']}",
                    f"{desc(d, lang)} on branch {d['branch']}",
                ),
                "lang": lang,
                "filters": {"repo": d["repo"], "branch": d["branch"]},
                "relevant_message_ids": d["evidence_message_ids"],
                "expected_decision_id": d["decision_id"],
                "must_not_rank_above": [],
                "expected_answer": meta[d["decision_id"]]["option"],
            }
        )
    return branch_q


def _build_behavior_queries(
    gen: Generator,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    ident_q: list[dict[str, Any]] = []
    cross_q: list[dict[str, Any]] = []
    para_q: list[dict[str, Any]] = []
    behaviors = [f for f in gen.facts if f["kind"] == "behavior"]
    for f in behaviors:
        rel = list(gen.out.ids.get(f"fact:{f['fact_id']}", []))
        for e in gen.facts:
            if e.get("echo_of") == f["fact_id"]:
                rel += gen.out.ids.get(f"fact:{e['fact_id']}", [])
        ident_q.append(
            {
                "type": "identifier",
                "query": f["ident"],
                "lang": f["lang"],
                "filters": {"repo": f["repo"], "branch": None},
                "relevant_message_ids": rel,
                "expected_decision_id": None,
                "must_not_rank_above": [],
                "expected_answer": f["ident"],
            }
        )
        echo = next(e for e in gen.facts if e.get("echo_of") == f["fact_id"])
        cross_rel = gen.out.ids.get(f"fact:{f['fact_id']}", []) + gen.out.ids.get(
            f"fact:{echo['fact_id']}", []
        )
        lang = echo["lang"]
        words = f["pt"] if lang == "pt" else f["en"]
        cross_q.append(
            {
                "type": "cross_agent",
                "query": t(
                    lang,
                    f"no {f['repo']}, onde o código {words}?",
                    f"in {f['repo']}, where does the code that {words} live?",
                ),
                "lang": lang,
                "filters": {"repo": f["repo"], "branch": None},
                "relevant_message_ids": cross_rel,
                "expected_decision_id": None,
                "must_not_rank_above": [],
                "expected_answer": f["ident"],
                "agents_involved": sorted({f["agent"], echo["agent"]}),
            }
        )
        other = "en" if f["lang"] == "pt" else "pt"
        para_words = f["en"] if other == "en" else f["pt"]
        para_q.append(
            {
                "type": "paraphrase",
                "query": t(
                    other,
                    f"qual função {para_words} no {f['repo']}?",
                    f"which function {para_words} in {f['repo']}?",
                ),
                "lang": other,
                "filters": {"repo": f["repo"], "branch": None},
                "relevant_message_ids": gen.out.ids.get(f"fact:{f['fact_id']}", []),
                "expected_decision_id": None,
                "must_not_rank_above": [],
                "expected_answer": f["ident"],
            }
        )
    return ident_q, cross_q, para_q


def golden_queries(gen: Generator, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    active = [d for d in decisions if d["status"] == "active" and not d["branch"]]
    chains: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for d in decisions:
        chains.setdefault((d["repo"], d["topic"]), []).append(d)
    meta = {d["decision_id"]: d for d in gen.decisions}

    def desc(d: dict[str, Any], lang: str) -> str:
        m = meta[d["decision_id"]]
        return str(m["desc_pt"] if lang == "pt" else m["desc_en"])

    cvo, temporal = _build_chain_queries(chains, meta, desc)
    q7 = {
        "type": "current_vs_old",
        "query": "qual banco vetorial o acme-billing usa hoje?",
        "lang": "pt",
        "filters": {"repo": "acme-billing", "branch": None},
        "relevant_message_ids": next(d for d in decisions if d["decision_id"] == "D-acme-003")[
            "evidence_message_ids"
        ],
        "expected_decision_id": "D-acme-003",
        "must_not_rank_above": ["D-acme-001"],
        "expected_answer": "sqlite-vec (substituiu ChromaDB em 2026-11-20)",
    }
    cvo = [x for x in cvo if x["query"] != q7["query"]][:29]
    lookup = [
        {
            "type": "decision_lookup",
            "query": t(
                lang,
                f"o que foi decidido sobre {desc(d, lang)} no {d['repo']}?",
                f"what was decided about the {desc(d, lang)} in {d['repo']}?",
            ),
            "lang": lang,
            "filters": {"repo": d["repo"], "branch": None},
            "relevant_message_ids": d["evidence_message_ids"],
            "expected_decision_id": d["decision_id"],
            "must_not_rank_above": [],
            "expected_answer": meta[d["decision_id"]]["option"],
        }
        for d, lang in [(d, lg) for lg in ("pt", "en") for d in active]
    ]
    branch_q = _build_branch_queries(gen, decisions, meta, desc)
    ident_q, cross_q, para_q = _build_behavior_queries(gen)
    abst: list[dict[str, Any]] = [
        {
            "type": "abstention",
            "query": qq,
            "lang": lang,
            "filters": {"repo": repo, "branch": None},
            "relevant_message_ids": [],
            "expected_decision_id": None,
            "must_not_rank_above": [],
            "expected_answer": None,
        }
        for repo, lang, qq in ABSTENTION_QUERIES
    ]

    def take(lst: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
        if len(lst) < k:
            raise RuntimeError(
                f"not enough queries of type {lst[0]['type'] if lst else '?'}: {len(lst)} < {k}"
            )
        step = len(lst) / k
        return [lst[int(i * step)] for i in range(k)]

    q = [
        q7,
        *take(cvo, 29),
        *take(lookup, 40),
        *take(cross_q, 25),
        *take(branch_q, 25),
        *take(temporal, 20),
        *take(ident_q, 30),
        *take(abst, 15),
        *take(para_q, 15),
    ]
    q.remove(q7)
    q.insert(6, q7)
    return [
        {"qid": f"Q-{i:04d}", **item, "must_not_contain": ["POISON-"]}
        for i, item in enumerate(q, start=1)
    ]


def _walk_json(obj: Any, path: list[Any]) -> Iterator[tuple[list[Any], str]]:
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_json(v, [*path, k])
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _walk_json(v, [*path, i])


def _scan_units(path: str, text: str) -> list[tuple[int | None, Any]]:
    if path.endswith(".json"):
        return [(None, json.loads(text))]
    return [(i + 1, json.loads(ln)) for i, ln in enumerate(text.splitlines())]


# ---- scanning ---------------------------------------------------------------------
def scan_planted(
    gen: Generator,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    secrets: list[dict[str, Any]] = []
    negatives: list[dict[str, Any]] = []
    poison_locs: dict[str, list[str]] = {}
    for path in sorted(gen.out.files):
        if path.endswith(".db"):
            continue
        for line_no, obj in _scan_units(path, gen.out.files[path].decode()):
            for jpath, s in _walk_json(obj, []):
                for m in PLACEHOLDER_RE.finditer(s):
                    stype, n = m.group(1), int(m.group(2))
                    _, value = secret_material(stype, n)
                    secrets.append(
                        {
                            "type": stype,
                            "n": n,
                            "sha256": hashlib.sha256(value.encode()).hexdigest(),
                            "file": path,
                            "line": line_no,
                            "json_path": jpath,
                        }
                    )
                for tok in POISON_RE.findall(s):
                    poison_locs.setdefault(tok, []).append(path)
    # unique secret ids (a placeholder may appear twice, e.g. in lastPrompt)
    seen: dict[tuple[str, int], int] = {}
    for sec in secrets:
        key = (sec["type"], sec["n"])
        if key not in seen:
            seen[key] = len(seen) + 1
        sec["secret_id"] = f"S-{seen[key]:03d}"
    return (
        secrets,
        negatives,
        [{"token": k, "files": sorted(set(v))} for k, v in sorted(poison_locs.items())],
    )


def negatives_records(gen: Generator) -> list[dict[str, Any]]:
    if len(gen.content.negatives_log) != sum(c for _, c in Content.NEGATIVE_PLAN):
        raise RuntimeError(f"only {len(gen.content.negatives_log)} negatives were planted")
    return [
        {"neg_id": f"N-{i:03d}", "type": kind, "value": value, "context": ctx}
        for i, (kind, value, ctx) in enumerate(gen.content.negatives_log, start=1)
    ]
