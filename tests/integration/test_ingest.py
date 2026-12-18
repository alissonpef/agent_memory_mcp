from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from memkeep.daemon import Services
from memkeep.ingest.pipeline import IngestStats
from memkeep.models.canonical import Agent
from memkeep.paths import discover_agent_roots
from memkeep.store.repo import FileRow


def _snapshot(svc: Services) -> tuple[dict[str, Any], set[str], set[str], set[str]]:
    counts = svc.store.counts()
    counts.pop("last_ingest_at")
    ids = {r[0] for r in svc.store.db.query("SELECT message_id FROM messages")}
    active = {
        r[0]
        for r in svc.store.db.query("SELECT message_id FROM messages WHERE is_active_branch = 1")
    }
    chunks = {r[0] for r in svc.store.db.query("SELECT chunk_id FROM chunks")}
    return counts, ids, active, chunks


def test_ingest_is_idempotent(
    synthetic_homes: Path, services_factory: Callable[..., Services]
) -> None:
    svc = services_factory()
    roots = discover_agent_roots([synthetic_homes])
    first = svc.pipeline.ingest_all(roots, full=True)
    assert first.files_error == 0, first.errors
    snap1 = _snapshot(svc)
    assert snap1[0]["sessions_main"] == 150  # 40 + 40 + 40 + 30 Antigravity (D-031)
    again = svc.pipeline.ingest_all(roots)
    assert again.files_unchanged == again.files_seen
    assert _snapshot(svc) == snap1
    full = svc.pipeline.ingest_all(roots, full=True)
    assert full.files_ingested == full.files_seen
    assert _snapshot(svc) == snap1
    # a fresh data dir from the same input yields the same message ids
    other = services_factory("other")
    other.pipeline.ingest_all(roots)
    assert _snapshot(other)[1] == snap1[1]


def _claude_home(tmp: Path, synthetic_homes: Path, name: str) -> Path:
    src = next((synthetic_homes / "claude" / ".claude" / "projects").glob(f"*/{name}"))
    dst = tmp / "home" / ".claude" / "projects" / src.parent.name / src.name
    dst.parent.mkdir(parents=True)
    shutil.copyfile(src, dst)
    return dst


def _first_main_claude(synthetic_homes: Path) -> str:
    files = sorted((synthetic_homes / "claude" / ".claude" / "projects").glob("*/*.jsonl"))
    return files[0].name


def _file_row(svc: Services, path: Path) -> FileRow:
    row = svc.store.get_file(str(path))
    assert row is not None
    return row


def _ingest(svc: Services, home: Path) -> IngestStats:
    return svc.pipeline.ingest_all(discover_agent_roots([home]))


def _line(obj: dict[str, Any]) -> bytes:
    return (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")


def _last_uuid(path: Path) -> tuple[str, str]:
    for raw in reversed(path.read_bytes().splitlines()):
        obj = json.loads(raw)
        if isinstance(obj.get("uuid"), str):
            return obj["uuid"], obj["sessionId"]
    raise AssertionError("no uuid line")


def test_incremental_append_reads_only_new_bytes(
    tmp_path: Path, synthetic_homes: Path, services_factory: Callable[..., Services]
) -> None:
    path = _claude_home(tmp_path, synthetic_homes, _first_main_claude(synthetic_homes))
    svc = services_factory()
    home = tmp_path / "home"
    _ingest(svc, home)
    before = _file_row(svc, path)
    assert before.committed_offset == path.stat().st_size
    parent, sid = _last_uuid(path)
    appended = _line(
        {
            "type": "user",
            "uuid": "11111111-2222-4333-8444-555555555555",
            "parentUuid": parent,
            "sessionId": sid,
            "timestamp": "2026-12-01T10:00:00.000Z",
            "message": {"role": "user", "content": "nova pergunta sobre o cache incremental"},
        }
    )
    partial = b'{"type":"assistant","uuid":"66'  # no newline: must not be consumed
    with path.open("ab") as fh:
        fh.write(appended + partial)
    stats = _ingest(svc, home)
    after = _file_row(svc, path)
    assert after.committed_offset - before.committed_offset == len(appended)
    assert stats.bytes_read == len(appended)
    assert stats.messages_upserted == 1
    # completing the partial line later is picked up from the committed offset
    rest = b'666666-7777-4888-8999-000000000000","sessionId":"' + sid.encode() + b'"}\n'
    with path.open("ab") as fh:
        fh.write(rest)
    stats2 = _ingest(svc, home)
    assert stats2.bytes_read == len(partial) + len(rest)
    assert _file_row(svc, path).committed_offset == path.stat().st_size


def test_rewind_in_later_append_deactivates_earlier_messages(
    tmp_path: Path, synthetic_homes: Path, services_factory: Callable[..., Services]
) -> None:
    path = _claude_home(tmp_path, synthetic_homes, _first_main_claude(synthetic_homes))
    svc = services_factory()
    home = tmp_path / "home"
    _ingest(svc, home)
    last, sid = _last_uuid(path)
    # find the first real user prompt: rewind to its parent and branch off from there
    first_prompt = None
    for raw in path.read_bytes().splitlines():
        obj = json.loads(raw)
        if obj.get("type") == "user" and isinstance(obj.get("message", {}).get("content"), str):
            first_prompt = obj
            break
    assert first_prompt is not None
    new_user = "aaaaaaaa-0000-4000-8000-000000000001"
    new_asst = "aaaaaaaa-0000-4000-8000-000000000002"
    with path.open("ab") as fh:
        fh.write(
            _line(
                {
                    "type": "user",
                    "uuid": new_user,
                    "parentUuid": first_prompt["parentUuid"],
                    "sessionId": sid,
                    "timestamp": "2026-12-02T10:00:00.000Z",
                    "message": {"role": "user", "content": "refazendo a partir do inicio"},
                }
            )
        )
        fh.write(
            _line(
                {
                    "type": "assistant",
                    "uuid": new_asst,
                    "parentUuid": new_user,
                    "sessionId": sid,
                    "timestamp": "2026-12-02T10:00:05.000Z",
                    "message": {
                        "id": "msg_new",
                        "role": "assistant",
                        "content": [{"type": "text", "text": "ok"}],
                    },
                }
            )
        )
        fh.write(_line({"type": "last-prompt", "leafUuid": new_asst, "sessionId": sid}))
    _ingest(svc, home)
    session_id = f"claude_code:{path.stem}"
    flags = {
        r[0].rsplit(":", 1)[1]: r[1]
        for r in svc.store.db.query(
            "SELECT message_id, is_active_branch FROM messages WHERE session_id = ?", (session_id,)
        )
    }
    assert flags[new_asst] == 1 and flags[new_user] == 1
    assert flags[first_prompt["uuid"]] == 0 and flags[last] == 0
    texts = " ".join(
        r[0]
        for r in svc.store.db.query(
            "SELECT text FROM chunks WHERE session_id = ? AND is_active = 1", (session_id,)
        )
    )
    assert "refazendo a partir do inicio" in texts


def test_resumed_session_copies_are_inherited_once(ingested: Services) -> None:
    dup = ingested.store.db.query(
        """SELECT native_id, COUNT(DISTINCT session_id) n, SUM(inherited = 0) owners
           FROM messages WHERE agent = 'claude_code' AND raw_type IN ('user', 'assistant')
           GROUP BY native_id HAVING n > 1"""
    )
    assert dup, "the dataset has 3 resumed Claude sessions with copied uuids"
    assert all(r["owners"] == 1 for r in dup)
    # no chunk text is indexed twice for a copied message
    copied = {r["native_id"] for r in dup}
    seen: dict[str, int] = {}
    for r in ingested.store.db.query("SELECT message_ids FROM chunks WHERE agent = 'claude_code'"):
        for mid in json.loads(r[0]):
            native = mid.rsplit(":", 1)[1]
            if native in copied:
                seen[native] = seen.get(native, 0) + 1
    assert seen and all(v >= 1 for v in seen.values())
    owners_by_native = {
        r[0]: r[1]
        for r in ingested.store.db.query(
            "SELECT native_id, session_id FROM messages "
            "WHERE agent = 'claude_code' AND inherited = 0"
        )
    }
    for r in ingested.store.db.query(
        "SELECT session_id, message_ids FROM chunks WHERE agent = 'claude_code'"
    ):
        for mid in json.loads(r[1]):
            native = mid.rsplit(":", 1)[1]
            if native in copied:
                assert owners_by_native[native] == r[0]


def test_codex_rollback_marks_dropped_turns(ingested: Services) -> None:
    rows = ingested.store.db.query(
        "SELECT session_id, discarded_message_count FROM sessions "
        "WHERE agent = 'codex' AND discarded_message_count > 0"
    )
    assert rows, "the dataset has Codex sessions with thread_rolled_back"


def test_gemini_rewinds_discard_messages(ingested: Services) -> None:
    n = ingested.store.db.scalar(
        "SELECT COUNT(*) FROM messages WHERE agent = 'gemini_cli' AND is_active_branch = 0"
    )
    assert n and n > 0
    inactive_chunks = ingested.store.db.scalar("SELECT COUNT(*) FROM chunks WHERE is_active = 0")
    assert inactive_chunks and inactive_chunks > 0
    assert (
        ingested.store.db.scalar(
            "SELECT COUNT(*) FROM embed_queue q JOIN chunks c ON c.chunk_rowid = q.chunk_rowid "
            "WHERE c.is_active = 0"
        )
        == 0
    )


def test_truncated_file_is_fully_reparsed(
    tmp_path: Path, synthetic_homes: Path, services_factory: Callable[..., Services]
) -> None:
    path = _claude_home(tmp_path, synthetic_homes, _first_main_claude(synthetic_homes))
    svc = services_factory()
    home = tmp_path / "home"
    _ingest(svc, home)
    sid = f"claude_code:{path.stem}"
    n_before = svc.store.db.scalar(
        "SELECT COUNT(*) FROM messages WHERE session_id = ? AND is_active_branch = 1", (sid,)
    )
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[: len(lines) // 2]))
    stats = _ingest(svc, home)
    assert stats.files_ingested == 1
    n_after = svc.store.db.scalar(
        "SELECT COUNT(*) FROM messages WHERE session_id = ? AND is_active_branch = 1", (sid,)
    )
    assert 0 < n_after < n_before
    assert _file_row(svc, path).committed_offset == path.stat().st_size


def test_tombstoned_file_and_session_are_skipped(
    tmp_path: Path, synthetic_homes: Path, services_factory: Callable[..., Services]
) -> None:
    path = _claude_home(tmp_path, synthetic_homes, _first_main_claude(synthetic_homes))
    svc = services_factory()
    svc.store.add_tombstone("file", str(path))
    stats = _ingest(svc, tmp_path / "home")
    assert stats.files_skipped == 1 and svc.store.counts()["messages"] == 0


def test_repos_resolved_to_six_git_repos(ingested: Services) -> None:
    repos = ingested.store.list_repos()
    assert sorted(r.name for r in repos) == [
        "acme-billing",
        "ledger-cli",
        "nimbus-infra",
        "orbit-mobile",
        "pixel-web",
        "sigma-ml",
    ]
    assert all(
        r.repo_id.startswith("git:") and r.is_confidential and not r.allow_cloud_llm for r in repos
    )
    assert all(r.remote_url and "@" not in r.remote_url for r in repos)
    orphan = ingested.store.db.scalar(
        "SELECT COUNT(*) FROM sessions WHERE repo_id IS NULL AND format_version != 'placeholder'"
    )
    assert orphan == 0


def test_gemini_branch_is_unknown_and_claude_native(ingested: Services) -> None:
    rows = {
        (r[0], r[1])
        for r in ingested.store.db.query("SELECT DISTINCT agent, branch_source FROM sessions")
    }
    assert (Agent.GEMINI_CLI.value, "unknown") in rows
    assert (Agent.CLAUDE_CODE.value, "native") in rows
    assert (Agent.CODEX.value, "native") in rows


def test_ingest_queues_chunks_without_loading_the_embedder(
    synthetic_homes: Path, tmp_path: Path
) -> None:
    """Regression (D-030): building the pipeline loaded the whole embedding model just to read
    its slug, so `ingest --no-embed` paid the model's RAM and load time."""
    from memkeep.config import load_settings
    from memkeep.daemon import build_services
    from memkeep.embed.st_embedder import model_slug
    from memkeep.paths import discover_agent_roots

    data = tmp_path / "data"
    settings = load_settings(
        data / "none.toml",
        {"data_dir": str(data), "embedding": {"provider": "sentence_transformers"}},
    )
    svc = build_services(settings)
    try:
        stats = svc.pipeline.ingest_all(discover_agent_roots([synthetic_homes]), full=True)
        assert stats.files_error == 0
        assert svc._embedder is None
        models = {r[0] for r in svc.db.query("SELECT DISTINCT model FROM embed_queue")}
        assert models == {model_slug(settings.embedding.model)} == {"me5small"}
    finally:
        svc.close()
