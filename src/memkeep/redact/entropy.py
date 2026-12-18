"""High-entropy and keyword detectors from detect-secrets (Apache-2.0), applied line by line."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from detect_secrets.plugins.high_entropy_strings import (
    Base64HighEntropyString,
    HexHighEntropyString,
)
from detect_secrets.plugins.keyword import KeywordDetector

log = logging.getLogger(__name__)

BASE64_LIMIT = 4.5
HEX_LIMIT = 3.0
_KEYWORD_HINTS = ("pass", "secret", "token", "key", "pwd", "credential", "auth")
# Shannon entropy of n chars is at most log2(n): a base64 string needs n >= 23 to exceed 4.5 and
# a hex string needs n >= 9 to exceed 3.0, so shorter quoted strings can never be reported.
_MIN_LEN = {"high-entropy-base64": 23, "high-entropy-hex": 9}
# every term of detect-secrets' keyword DENYLIST contains one of these (superset gate)
_DENYLIST_STEMS = ("key", "pass", "pwd", "secret", "contrase")


@dataclass(frozen=True)
class EntropyHit:
    rule_id: str
    start: int
    end: int


MIN_SCAN_LINE_LEN = 12


class EntropyDetector:
    """Wraps detect-secrets' ``analyze_line`` API (verified on detect-secrets 1.5)."""

    def __init__(self) -> None:
        self._plugins = (
            ("high-entropy-base64", Base64HighEntropyString(limit=BASE64_LIMIT)),
            ("high-entropy-hex", HexHighEntropyString(limit=HEX_LIMIT)),
            ("keyword-detector", KeywordDetector()),
        )

    def scan(self, text: str) -> Iterator[EntropyHit]:
        offset = 0
        for line in text.splitlines(keepends=True):
            stripped = line.rstrip("\r\n")
            if len(stripped) >= MIN_SCAN_LINE_LEN and self._worth_scanning(stripped):
                yield from self._scan_line(stripped, offset)
            offset += len(line)

    @staticmethod
    def _worth_scanning(line: str) -> bool:
        if '"' in line or "'" in line:
            return True
        low = line.lower()
        return any(h in low for h in _KEYWORD_HINTS)

    @staticmethod
    def _candidates(rule_id: str, plugin: Any, line: str) -> str | None:
        """Only the quoted strings long enough to pass the plugin's entropy limit, re-quoted, so
        detect-secrets computes entropy for a handful of strings instead of every JSON key."""
        if rule_id == "keyword-detector":
            low = line.lower()
            return line if any(stem in low for stem in _DENYLIST_STEMS) else None
        min_len = _MIN_LEN.get(rule_id)
        if min_len is None:
            return line
        values = [m.group(2) for m in plugin.regex.finditer(line) if len(m.group(2)) >= min_len]
        return " ".join(f'"{v}"' for v in values) if values else None

    def _scan_line(self, line: str, offset: int) -> Iterator[EntropyHit]:
        for rule_id, plugin in self._plugins:
            subject = self._candidates(rule_id, plugin, line)
            if subject is None:
                continue
            try:
                found = plugin.analyze_line(filename="memkeep.txt", line=subject, line_number=1)
            except Exception:  # noqa: BLE001  # detect-secrets plugin failure must never abort ingestion
                log.debug("entropy_plugin_error", extra={"event": "entropy_plugin_error"})
                continue
            for secret in found:
                value = secret.secret_value
                if not value:
                    continue
                start = line.find(value)
                while start != -1:
                    yield EntropyHit(rule_id, offset + start, offset + start + len(value))
                    start = line.find(value, start + len(value))
