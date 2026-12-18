"""Structured JSON logging that never carries content (PRD 5.15, R3).

Every record becomes one JSON object with ``ts``, ``level``, ``logger`` and ``event`` (the
message), plus the allow-listed context fields (agent, file_id, session_id, duration_ms, ...).
A message longer than ``MAX_EVENT_CHARS`` is cut: transcripts must never travel in a log line,
and the call sites log codes and ids only. ``tests/security/test_logs_have_no_content.py``
ingests the synthetic dataset at DEBUG and checks that nothing planted or long comes out.
"""

from __future__ import annotations

import json
import logging
import sys
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import IO


def safe_frames(exc: BaseException, limit: int = 12) -> str:
    """Return stack frames without the exception message (which may quote transcript text)."""
    frames = traceback.extract_tb(exc.__traceback__)[-limit:]
    return " <- ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in reversed(frames))


MAX_EVENT_CHARS = 200
CONTEXT_FIELDS = (
    "agent",
    "file_id",
    "session_id",
    "repo_id",
    "duration_ms",
    "code",
    "count",
    "status",
    "provider",
    "purpose",
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()
        if len(msg) > MAX_EVENT_CHARS:
            msg = msg[: MAX_EVENT_CHARS - 1] + "…"
        doc: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
            + "Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": msg,
        }
        for f in CONTEXT_FIELDS:
            if hasattr(record, f):
                doc[f] = getattr(record, f)
        if record.exc_info and record.exc_info[0] is not None:
            doc["exc_type"] = record.exc_info[0].__name__  # the type only: messages may quote text
        return json.dumps(doc, ensure_ascii=False)


def configure_logging(
    level: str = "INFO", *, stream: IO[str] | None = None, json_format: bool = True
) -> logging.Handler:
    """Install one handler on the root logger (replacing ours from an earlier call)."""
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_memkeep", False):
            root.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(
        JsonFormatter()
        if json_format
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    handler._memkeep = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level.upper())
    return handler
