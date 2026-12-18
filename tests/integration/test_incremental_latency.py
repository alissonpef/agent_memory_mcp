"""Watcher → ingest → FTS: an appended message is searchable in under 5 s (PRD 7.1, RNF-02)."""

from __future__ import annotations

import json
import shutil
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from conftest import build_test_services
from memkeep.backend import LocalBackend
from memkeep.daemon import Daemon, Services
from memkeep.models.search import SearchMemoryInput
from memkeep.paths import discover_agent_roots

DEADLINE_S = 5.0


@pytest.fixture
def live_home(synthetic_homes: Path, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    shutil.copytree(synthetic_homes, home)
    return home


@pytest.fixture
def daemon(live_home: Path, tmp_path: Path) -> Iterator[tuple[Daemon, Services]]:
    svc = build_test_services(tmp_path / "data")
    svc.settings.sources.debounce_s = 0.2
    d = Daemon(svc, discover_agent_roots([live_home]), watch=True, embed=False)
    d.start()
    assert d.wait_idle(60), "initial scan did not finish"
    yield d, svc
    d.stop()
    svc.close()


def _append_user_message(path: Path, text: str) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    first_user = next(json.loads(x) for x in lines if '"type":"user"' in x)
    line = {
        **{k: v for k, v in first_user.items() if k != "promptId"},
        "parentUuid": last.get("uuid"),
        "uuid": str(uuid.uuid4()),
        "timestamp": "2026-12-31T23:59:00.000Z",
        "message": {"role": "user", "content": text},
    }
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(line, ensure_ascii=False) + "\n")


def test_append_visible_in_lexical_search_under_5s(
    daemon: tuple[Daemon, Services], live_home: Path
) -> None:
    _, svc = daemon
    target = next(
        (live_home / "claude" / ".claude" / "projects").glob("-home-dev-work-acme-billing/*.jsonl")
    )
    word = "zumbificador" + uuid.uuid4().hex[:6]
    backend = LocalBackend(svc, fallback_cwd="")
    req = SearchMemoryInput(query=word, repo="acme-billing", mode="lexical")
    assert backend.search(req).hits == []
    start = time.monotonic()
    _append_user_message(target, f"Agora renomeie o módulo {word} para algo claro.")
    found_after = None
    while time.monotonic() - start < DEADLINE_S + 5:
        if any(word in h.snippet for h in backend.search(req).hits):
            found_after = time.monotonic() - start
            break
        time.sleep(0.05)
    assert found_after is not None, "appended message never became searchable"
    assert found_after < DEADLINE_S, f"took {found_after:.2f}s"


def test_poll_picks_up_changes_without_watcher(live_home: Path, tmp_path: Path) -> None:
    svc = build_test_services(tmp_path / "data")
    svc.settings.sources.poll_interval_s = 0.3
    d = Daemon(svc, discover_agent_roots([live_home]), watch=False, embed=False)
    try:
        d.start()
        assert d.wait_idle(60)
        target = next(
            (live_home / "claude" / ".claude" / "projects").glob(
                "-home-dev-work-acme-billing/*.jsonl"
            )
        )
        word = "pollificador" + uuid.uuid4().hex[:6]
        _append_user_message(target, f"Verifique {word} no relatório.")
        req = SearchMemoryInput(query=word, repo="acme-billing", mode="lexical")
        deadline = time.monotonic() + 10
        while (
            time.monotonic() < deadline and not LocalBackend(svc, fallback_cwd="").search(req).hits
        ):
            time.sleep(0.1)
        assert LocalBackend(svc, fallback_cwd="").search(req).hits
    finally:
        d.stop()
        svc.close()


def test_rescan_job_ids_complete(daemon: tuple[Daemon, Services]) -> None:
    d, _ = daemon
    job = d.rescan("claude_code", False)
    assert d.wait_idle(30)
    assert job in d.done_jobs
    assert d.last_stats is not None and d.last_stats.files_error == 0
