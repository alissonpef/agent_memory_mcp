"""Shared by the external-dataset converters: write conversations as Claude Code transcripts.

The output tree is ``<out>/homes/claude/.claude/projects/<slug>/<session>.jsonl`` so that
``memkeep ingest --homes <out>/homes`` reads it like a real history. Ids are deterministic
(uuid5), which lets the converters publish golden labels as ``claude_code:<session>:<uuid>``.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

NS = uuid.UUID("6f1c6b0e-5a0e-4d57-9a54-2d3b2a1e7c11")
VERSION = "2.1.339"


def det_uuid(*parts: str) -> str:
    return str(uuid.uuid5(NS, "/".join(parts)))


def message_id(session: str, native: str) -> str:
    return f"claude_code:{session}:{native}"


def slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class SessionSpec:
    """Parameters for writing one synthetic Claude Code JSONL session."""

    cwd: str
    session: str
    turns: Iterable[tuple[str, str]]
    start: datetime
    branch: str = "main"


def write_session(out: Path, spec: SessionSpec) -> list[tuple[str, str, str]]:
    """Write one session. Returns ``(role, message_id, text)`` per written turn."""
    cwd, session, turns, start, branch = (
        spec.cwd,
        spec.session,
        spec.turns,
        spec.start,
        spec.branch,
    )
    d = out / "homes" / "claude" / ".claude" / "projects" / slug(cwd)
    d.mkdir(parents=True, exist_ok=True)
    parent: str | None = None
    written: list[tuple[str, str, str]] = []
    lines: list[str] = []
    for i, (role, text) in enumerate(turns):
        uid = det_uuid(session, str(i))
        ts = (start + timedelta(seconds=30 * i)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        base: dict[str, Any] = {
            "parentUuid": parent,
            "isSidechain": False,
            "userType": "external",
            "cwd": cwd,
            "sessionId": session,
            "version": VERSION,
            "gitBranch": branch,
            "entrypoint": "cli",
            "uuid": uid,
            "timestamp": ts,
        }
        doc: dict[str, Any]
        if role == "user":
            doc = {**base, "type": "user", "message": {"role": "user", "content": text}}
        else:
            doc = {
                **base,
                "type": "assistant",
                "message": {
                    "id": f"msg_{uid[:24]}",
                    "type": "message",
                    "role": "assistant",
                    "model": "external",
                    "content": [{"type": "text", "text": text}],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 0, "output_tokens": 0},
                },
            }
        lines.append(json.dumps(doc, ensure_ascii=False))
        written.append((role, message_id(session, uid), text))
        parent = uid
    (d / f"{session}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return written
