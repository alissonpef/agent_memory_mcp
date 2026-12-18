"""Incremental JSONL reader (PRD section 5.6, normative rules 1-5).

1. Binary mode; seek to ``committed_offset``; read 1 MiB blocks; only complete lines (ending in
   ``\\n``) are consumed. A trailing partial line never advances the offset.
2. Full reparse from byte 0 when the file shrank, or when the hash of the first bytes or of the
   256 bytes before the offset changed (file rewritten or truncated and regrown).
3. Invalid JSON on a complete line: ``ParseWarning(code="bad_json")``; the offset still advances.
4. UTF-8 decoded with ``errors="replace"``; a warning is recorded when a replacement happened.
5. Windows "file in use" (``PermissionError`` / errno 13 or 32): exponential backoff retry
   (0.2 s → 3.2 s, 5 attempts), then ``FileBusyError`` so the scanner retries on the next pass.
"""

from __future__ import annotations

import errno
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from memkeep.parsers.base import IngestCursor, ParseWarning

HEAD_BYTES = 4096
TAIL_BYTES = 256
BLOCK_BYTES = 1 << 20
RETRY_DELAYS = (0.2, 0.4, 0.8, 1.6, 3.2)


class FileBusyError(OSError):
    """The file stayed locked by another process after all retries."""


def _is_busy(exc: OSError) -> bool:
    return isinstance(exc, PermissionError) or exc.errno in (errno.EACCES, 32)


def with_retry[T](fn: Callable[[], T], sleep: Callable[[float], None] = time.sleep) -> T:
    last: OSError | None = None
    for delay in (0.0, *RETRY_DELAYS):
        if delay:
            sleep(delay)
        try:
            return fn()
        except OSError as exc:
            if not _is_busy(exc):
                raise
            last = exc
    raise FileBusyError(errno.EBUSY, f"file busy after retries: {last}")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_range(fh: IO[bytes], start: int, end: int) -> bytes:
    fh.seek(start)
    return fh.read(max(0, end - start))


def fingerprints(fh: IO[bytes], offset: int) -> tuple[str, str]:
    """``(head_sha256, tail_sha256)`` of the bytes that were committed up to ``offset``."""
    head = _read_range(fh, 0, min(HEAD_BYTES, offset))
    tail = _read_range(fh, max(0, offset - TAIL_BYTES), offset)
    return _sha(head), _sha(tail)


@dataclass
class JsonlLine:
    line_no: int  # 1-based, counted from the start of the file
    offset: int  # byte offset of the first byte of the line
    obj: dict[str, Any] | None  # None when the line is not a JSON object


@dataclass
class JsonlRead:
    """Result of one incremental read; iterate ``lines`` once, then read ``new_cursor``."""

    path: Path
    start_offset: int
    full_reparse: bool
    reparse_reason: str | None
    warnings: list[ParseWarning] = field(default_factory=list)
    _cursor: IngestCursor | None = None
    _consumed: int = 0
    _lines: int = 0
    _base_lines: int = 0

    @property
    def bytes_read(self) -> int:
        return self._consumed

    @property
    def new_cursor(self) -> IngestCursor:
        if self._cursor is None:
            raise RuntimeError("iterate the lines before reading the cursor")
        return self._cursor


def needs_full_reparse(fh: IO[bytes], size: int, cursor: IngestCursor | None) -> str | None:
    if cursor is None or cursor.committed_offset <= 0:
        return None
    off = cursor.committed_offset
    if size < off:
        return "truncated"
    head, tail = fingerprints(fh, off)
    if cursor.head_sha256 and head != cursor.head_sha256:
        return "head_changed"
    if cursor.tail_sha256 and tail != cursor.tail_sha256:
        return "tail_changed"
    return None


def read_jsonl(
    path: Path,
    cursor: IngestCursor | None,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[JsonlRead, Iterator[JsonlLine]]:
    """Open ``path`` and return the read state plus a generator of new complete lines.

    The generator holds the file open until exhausted; the cursor is final afterwards.
    """
    fh: IO[bytes] = with_retry(lambda: path.open("rb"), sleep)
    try:
        size = path.stat().st_size
        reason = needs_full_reparse(fh, size, cursor)
    except BaseException:
        fh.close()
        raise
    full = cursor is None or cursor.committed_offset <= 0 or reason is not None
    start = 0 if full else cursor.committed_offset  # type: ignore[union-attr]
    state = JsonlRead(
        path=path,
        start_offset=start,
        full_reparse=full,
        reparse_reason=reason,
        _base_lines=0 if full or cursor is None else cursor.committed_lines,
    )
    return state, _iterate(fh, state)


def _emit_chunk(
    complete: bytes, line_no: int, line_start: int, st: JsonlRead
) -> tuple[list[JsonlLine], int, int]:
    out: list[JsonlLine] = []
    for raw in complete.split(b"\n")[:-1]:
        line_no += 1
        this_offset = line_start
        line_start += len(raw) + 1
        st._consumed = line_start - st.start_offset
        st._lines = line_no - st._base_lines
        stripped = raw.strip()
        if stripped:
            out.append(JsonlLine(line_no, this_offset, _decode(stripped, line_no, this_offset, st)))
    return out, line_no, line_start


def _iterate(fh: IO[bytes], st: JsonlRead) -> Iterator[JsonlLine]:
    try:
        fh.seek(st.start_offset)
        line_no, buf, buf_start = st._base_lines, b"", st.start_offset
        while block := fh.read(BLOCK_BYTES):
            buf += block
            last_nl = buf.rfind(b"\n")
            if last_nl < 0:
                continue
            complete, buf = buf[: last_nl + 1], buf[last_nl + 1 :]
            items, line_no, buf_start = _emit_chunk(complete, line_no, buf_start, st)
            yield from items
        end = st.start_offset + st._consumed
        head, tail = fingerprints(fh, end)
        st._cursor = IngestCursor(
            committed_offset=end,
            committed_lines=st._base_lines + st._lines,
            head_sha256=head,
            tail_sha256=tail,
        )
    finally:
        fh.close()


def _decode(raw: bytes, line_no: int, offset: int, st: JsonlRead) -> dict[str, Any] | None:
    text = raw.decode("utf-8", errors="replace")
    if "�" in text and "�".encode() not in raw:
        st.warnings.append(ParseWarning(line=line_no, offset=offset, code="utf8_replaced"))
    try:
        obj = json.loads(text)
    except ValueError:
        st.warnings.append(ParseWarning(line=line_no, offset=offset, code="bad_json"))
        return None
    if not isinstance(obj, dict):
        st.warnings.append(ParseWarning(line=line_no, offset=offset, code="not_an_object"))
        return None
    return obj
