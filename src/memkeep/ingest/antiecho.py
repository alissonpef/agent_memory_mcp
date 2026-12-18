"""Feedback-loop prevention (PRD 3.1.6).

Calls to memkeep's own MCP tools, and their results, show up in the agents' transcripts. They are
kept as ``kind=META`` with the result text blanked, and never indexed, so memkeep never reads its
own answers back as new memory.

Naming per agent (docs/formats/libraries.md): Claude Code and Codex ``mcp__memkeep__<tool>``,
Gemini CLI ``mcp_memkeep_<tool>``; Antigravity is covered by the configurable regex.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from memkeep.models.canonical import ContentKind
from memkeep.parsers.base import RawMessage


class AntiEcho:
    def __init__(self, pattern: str) -> None:
        self._rx = re.compile(pattern)

    def is_echo_tool(self, name: str | None) -> bool:
        return bool(name) and self._rx.search(name or "") is not None

    def apply(self, messages: Iterable[RawMessage], echo_calls: set[str]) -> int:
        """Mark echo calls/results in place. ``echo_calls`` (call ids of the session already
        known to be memkeep calls) is read and extended. Returns how many messages changed."""
        changed = 0
        for m in messages:
            if m.kind == ContentKind.TOOL_RESULT or m.tool_result_for:
                if m.tool_result_for and m.tool_result_for in echo_calls:
                    m.kind = ContentKind.META
                    m.text = ""
                    for c in m.tool_calls:
                        c.result = None
                    changed += 1
                continue
            echo = [c for c in m.tool_calls if self.is_echo_tool(c.name)]
            if not echo:
                continue
            for c in echo:
                if c.call_id:
                    echo_calls.add(c.call_id)
                c.args = {}
                c.result = None
            if len(echo) == len(m.tool_calls) and not m.text.strip():
                m.kind = ContentKind.META
            changed += 1
        return changed
