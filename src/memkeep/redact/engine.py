"""Redactor: keyword prefilter → regex rules → entropy detectors → span merge → replacement."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from memkeep.models.guards import RedactedText
from memkeep.redact.entropy import EntropyDetector
from memkeep.redact.fingerprint import fingerprint
from memkeep.redact.rules import KeywordIndex, Rule, default_rules, shannon_entropy

PLACEHOLDER_RE = re.compile(r"\[REDACTED:[a-z0-9\-]+:[0-9a-f]{8}\]")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_IMAGE_B64_PREFIXES = ("iVBORw0KGgo", "/9j/", "R0lGOD", "UklGR", "PHN2Zy", "Qk0")
_KNOWN_ID_PREFIXES = (
    "msg_",
    "toolu_",
    "req_",
    "call_",
    "chatcmpl-",
    "resp_",
    "rs_",
    "fc_",
    "item_",
    "srvtoolu_",
)
_GIT_CONTEXT = re.compile(r"(?i)\b(commit|sha|head|rev|revision|hash|merge|cherry|tree|blob)\b")
_INTEGRITY_CONTEXT = re.compile(r"(?i)sha(1|256|384|512)-$")
_INTEGRITY_VALUE = re.compile(r"(?i)^sha(1|256|384|512)-[A-Za-z0-9+/]+={0,2}\\*$")
_MAX_SNIPPET_CONTEXT = 48
# bound on overlapping re-searches after rejected matches (keeps find() linear in practice)
_MAX_RETRIES_PER_RULE = 64


@dataclass(frozen=True)
class Finding:
    rule_id: str
    start: int
    end: int
    fingerprint: str


@dataclass
class RedactionResult:
    text: RedactedText
    findings: list[Finding] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.findings)


def _global_allow(secret: str, text: str, start: int, precision: str) -> bool:
    """Anti false-positive allowlist shared by all low-precision detections."""
    if PLACEHOLDER_RE.search(secret) or secret.startswith("[REDACTED"):
        return True
    if "{{SECRET:" in secret or "POISON-" in secret:
        return "{{SECRET:" in secret
    if precision == "high":
        return False
    before = text[max(0, start - 30) : start]
    is_hex = bool(_HEX_RE.match(secret))
    hex_allowed = is_hex and (
        len(secret) in (7, 8, 10, 12, 40, 64, 128)
        or bool(_GIT_CONTEXT.search(text[max(0, start - 40) : start]))
    )
    return (
        bool(_UUID_RE.match(secret))
        or hex_allowed
        or secret.startswith(_IMAGE_B64_PREFIXES)
        or bool(_INTEGRITY_VALUE.match(secret))
        or "base64," in before
        or bool(_INTEGRITY_CONTEXT.search(before))
        or secret.startswith(_KNOWN_ID_PREFIXES)
    )


def _line_at(text: str, start: int, end: int) -> str:
    ls = text.rfind("\n", 0, start) + 1
    le = text.find("\n", end)
    return text[ls : le if le != -1 else len(text)]


def _secret_span(rule: Rule, m: re.Match[str]) -> tuple[int, int]:
    if rule.secret_group is not None and rule.secret_group <= (m.re.groups or 0):
        g = rule.secret_group
        if m.group(g) is not None:
            return m.start(g), m.end(g)
    if m.re.groups:
        for g in range(1, m.re.groups + 1):
            if m.group(g):
                return m.start(g), m.end(g)
    return m.start(), m.end()


def _merge(spans: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Merge overlapping spans into their union; the rule of the largest span is kept."""
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    merged: list[tuple[int, int, str, int]] = []
    for start, end, rid in spans:
        if merged and start < merged[-1][1]:
            ps, pe, prid, plen = merged[-1]
            keep = rid if (end - start) > plen else prid
            merged[-1] = (ps, max(pe, end), keep, max(plen, end - start))
        else:
            merged.append((start, end, rid, end - start))
    return [(s, e, r) for s, e, r, _ in merged]


class Redactor:
    """Detects and replaces secrets with ``[REDACTED:<rule_id>:<fp8>]``."""

    def __init__(
        self,
        salt: bytes,
        rules: Iterable[Rule] | None = None,
        use_entropy: bool = True,
        precision: str | None = None,
    ) -> None:
        all_rules = tuple(rules) if rules is not None else default_rules()
        self._rules = tuple(r for r in all_rules if precision is None or r.precision == precision)
        self._keywords = KeywordIndex(self._rules)
        self._salt = salt
        self._entropy = EntropyDetector() if use_entropy else None

    def find(self, text: str) -> list[tuple[int, int, str]]:
        """Return merged ``(start, end, rule_id)`` spans of secrets in ``text``."""
        if not text:
            return []
        spans: list[tuple[int, int, str]] = []
        for i in self._keywords.candidates(text.lower()):
            spans.extend(self._rule_spans(self._rules[i], text))
        if self._entropy is not None:
            for hit in self._entropy.scan(text):
                secret = text[hit.start : hit.end]
                if _global_allow(secret, text, hit.start, "low"):
                    continue
                spans.append((hit.start, hit.end, hit.rule_id))
        return _merge(spans)

    @staticmethod
    def _accept(rule: Rule, m: re.Match[str], text: str) -> tuple[int, int] | None:
        s, e = _secret_span(rule, m)
        secret = text[s:e]
        if not secret.strip():
            return None
        if rule.entropy is not None and shannon_entropy(secret) < rule.entropy:
            return None
        if _global_allow(secret, text, s, rule.precision):
            return None
        if rule.allowlists:
            line = _line_at(text, s, e)
            if any(al.allows(secret, m.group(0), line) for al in rule.allowlists):
                return None
        return s, e

    def _rule_spans(self, rule: Rule, text: str) -> list[tuple[int, int, str]]:
        """All accepted matches of ``rule``.

        A rejected match does not hide an overlapping later one: the search resumes one char
        after the rejected match's start. Example: in ``credential to test locally:
        client_secret=X`` the first match (keyword ``credential``) is allowlisted, and the
        inner ``client_secret=X`` must still be found.
        """
        out: list[tuple[int, int, str]] = []
        pos = 0
        retries = 0
        while pos <= len(text):
            m = rule.regex.search(text, pos)
            if m is None:
                break
            span = self._accept(rule, m, text)
            if span is not None:
                out.append((span[0], span[1], rule.id))
                pos = max(m.end(), m.start() + 1)
                continue
            retries += 1
            overlap_ok = retries <= _MAX_RETRIES_PER_RULE
            pos = m.start() + 1 if overlap_ok else max(m.end(), m.start() + 1)
        return out

    def redact(self, text: str) -> RedactionResult:
        spans = self.find(text)
        if not spans:
            return RedactionResult(RedactedText.trusted(text))
        out: list[str] = []
        findings: list[Finding] = []
        cursor = 0
        for start, end, rid in spans:
            fp = fingerprint(text[start:end], self._salt)
            out.append(text[cursor:start])
            out.append(f"[REDACTED:{rid}:{fp}]")
            findings.append(Finding(rid, start, end, fp))
            cursor = end
        out.append(text[cursor:])
        return RedactionResult(RedactedText.trusted("".join(out)), findings)

    def redact_json(self, obj: Any) -> tuple[Any, list[Finding]]:
        """Recursively redact every string inside a JSON-like value (keys included)."""
        findings: list[Finding] = []

        def walk(v: Any) -> Any:
            if isinstance(v, str):
                r = self.redact(v)
                findings.extend(r.findings)
                return str(r.text)
            if isinstance(v, dict):
                return {walk(k) if isinstance(k, str) else k: walk(x) for k, x in v.items()}
            if isinstance(v, list):
                return [walk(x) for x in v]
            return v

        return walk(obj), findings


@lru_cache(maxsize=1)
def _residual_redactor() -> Redactor:
    return Redactor(salt=b"residual-check", use_entropy=False, precision="high")


def default_residual_checker(text: str) -> list[str]:
    """Rule ids of high-precision rules that still match ``text`` (used by RedactedText)."""
    return [rid for _, _, rid in _residual_redactor().find(text)]
