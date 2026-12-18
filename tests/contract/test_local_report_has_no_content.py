"""Phase 0, criterion 6: the committed local format report holds only schema and counts."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

REPORT = Path(__file__).resolve().parents[2] / "docs" / "guides" / "formats" / "local_report.json"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
ABS_PATH = re.compile(
    r"(^[A-Za-z]:[\\/])|(^\\\\)|(^/(home|Users|root|mnt|var|tmp|opt|etc)/)|(^~[\\/])"
)


def _strings(obj: Any) -> Iterator[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


def test_local_report_exists_and_has_no_content() -> None:
    assert REPORT.is_file()
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    strings = list(_strings(report))
    assert strings
    too_long = [s[:20] for s in strings if len(s) > 64]
    assert too_long == []
    abs_paths = [s for s in strings if ABS_PATH.search(s)]
    assert abs_paths == []
    emails = [s for s in strings if EMAIL.search(s)]
    assert emails == []
