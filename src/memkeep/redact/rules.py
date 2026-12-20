"""Load and compile redaction rules (gitleaks-derived + custom) from TOML."""

from __future__ import annotations

import math
import re
import tomllib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from memkeep.config_resources import config_resource_dir


@dataclass(frozen=True)
class Allowlist:
    target: str  # "secret" | "match" | "line"
    regexes: tuple[re.Pattern[str], ...]
    stopwords: tuple[str, ...]

    def allows(self, secret: str, match: str, line: str) -> bool:
        if self.stopwords:
            low = secret.lower()
            if any(sw.lower() in low for sw in self.stopwords):
                return True
        subject = {"match": match, "line": line}.get(self.target, secret)
        return any(rx.search(subject) for rx in self.regexes)


@dataclass(frozen=True)
class Rule:
    id: str
    regex: re.Pattern[str]
    secret_group: int | None
    entropy: float | None
    keywords: tuple[str, ...]
    precision: str  # "high" | "low"
    allowlists: tuple[Allowlist, ...]


def shannon_entropy(data: str) -> float:
    if not data:
        return 0.0
    counts = Counter(data)
    n = len(data)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _compile_rule(raw: dict[str, Any]) -> Rule:
    allowlists = []
    for al in raw.get("allowlists", []) or []:
        if not isinstance(al, dict):
            raise TypeError(f"Expected dict allowlist entry, got {type(al).__name__}")
        allowlists.append(
            Allowlist(
                target=str(al.get("regex_target", "secret")),
                regexes=tuple(re.compile(x) for x in al.get("regexes", [])),
                stopwords=tuple(str(s) for s in al.get("stopwords", [])),
            )
        )
    sg = raw.get("secret_group")
    ent = raw.get("entropy")
    return Rule(
        id=str(raw["id"]),
        regex=re.compile(str(raw["regex"])),
        secret_group=int(sg) if isinstance(sg, int) else None,
        entropy=float(ent) if isinstance(ent, (int, float)) else None,
        keywords=tuple(str(k).lower() for k in raw.get("keywords", []) or []),
        precision=str(raw.get("precision", "high")),
        allowlists=tuple(allowlists),
    )


def rule_files(base: Path | None = None) -> list[Path]:
    root = (base or config_resource_dir()) / "redaction"
    return [root / "gitleaks_rules.toml", root / "custom_rules.toml"]


def load_rules_from(paths: list[Path]) -> list[Rule]:
    rules: list[Rule] = []
    for p in paths:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
        rules.extend(_compile_rule(r) for r in data.get("rules", []))
    return rules


@lru_cache(maxsize=1)
def default_rules() -> tuple[Rule, ...]:
    return tuple(load_rules_from(rule_files()))


def _trie_pattern(words: Iterable[str]) -> str:
    """Regex alternation built from a trie: one C-level pass, greedy (longest word wins)."""
    trie: dict[str, Any] = {}
    for w in words:
        node = trie
        for ch in w:
            node = node.setdefault(ch, {})
        node[""] = {}

    def build(node: dict[str, Any]) -> str:
        end = "" in node
        branches = [re.escape(ch) + build(sub) for ch, sub in sorted(node.items()) if ch]
        if not branches:
            return ""
        body = branches[0] if len(branches) == 1 else "(?:" + "|".join(branches) + ")"
        return f"(?:{body})?" if end else body

    return build(trie)


class KeywordIndex:
    """Which rules can match a text, from one scan for all keywords (gitleaks-style prefilter).

    A zero-width lookahead tries the trie at every position, so overlapping keywords are seen;
    the trie returns the longest keyword at each position and the prefix closure adds the
    shorter keywords that start there.
    """

    def __init__(self, rules: Iterable[Rule]) -> None:
        self.always: list[int] = []
        self._by_kw: dict[str, list[int]] = {}
        for i, r in enumerate(rules):
            if not r.keywords:
                self.always.append(i)
            for k in {k.lower() for k in r.keywords}:
                self._by_kw.setdefault(k, []).append(i)
        kws = sorted(self._by_kw)
        self._prefixes = {k: [p for p in kws if k.startswith(p)] for k in kws}
        self._rx = re.compile(f"(?=({_trie_pattern(kws)}))") if kws else None

    def candidates(self, lowered: str) -> list[int]:
        idx = set(self.always)
        if self._rx is not None:
            for found in {m.group(1) for m in self._rx.finditer(lowered)}:
                for k in self._prefixes.get(found, ()):
                    idx.update(self._by_kw[k])
        return sorted(idx)
