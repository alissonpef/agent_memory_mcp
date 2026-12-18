"""MCP tools through the SDK's in-process ``Client`` (PRD 7.1, criterion 5).

Input schemas are pinned by ``tests/mcp/snapshots/<tool>.input.json``. After a deliberate
contract change, regenerate them with ``UPDATE_MCP_SNAPSHOTS=1 uv run pytest tests/mcp``
and review the diff.
"""

from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import anyio
import pytest
from conftest import clone_services
from mcp import Client

from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.mcp_server.tools import MVP_TOOL_NAMES, build_server, parse_tool_error
from memkeep.models.handoff import Handoff
from memkeep.models.search import SearchResponse
from memkeep.models.tools import (
    ListSessionsOutput,
    MemoryStatus,
    RememberOutput,
    SessionContextOutput,
)

SNAPSHOTS = Path(__file__).parent / "snapshots"


def run_with(
    services: Services, body: Callable[[Client], Awaitable[None]], *, v1: bool = True
) -> None:
    async def main() -> None:
        server = build_server(LocalBackend(services, fallback_cwd=""), v1=v1)
        async with Client(server) as client:
            await body(client)

    anyio.run(main)


@pytest.fixture
def writable(seeded: Services, tmp_path: Path) -> Iterator[Services]:
    svc = clone_services(seeded, tmp_path / "data")
    yield svc
    svc.close()


def test_list_tools_matches_snapshots(seeded: Services) -> None:
    async def body(client: Client) -> None:
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == set(MVP_TOOL_NAMES)
        assert len(tools) == 6
        for t in tools:
            path = SNAPSHOTS / f"{t.name}.input.json"
            actual = json.dumps(t.input_schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
            if os.environ.get("UPDATE_MCP_SNAPSHOTS") == "1":
                path.write_text(actual, encoding="utf-8", newline="\n")
            assert path.exists(), f"missing snapshot {path.name}"
            assert json.loads(path.read_text(encoding="utf-8")) == t.input_schema, t.name
            assert t.output_schema is not None and t.description

    run_with(seeded, body, v1=False)


def test_search_memory_current_decision_first(seeded: Services) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool(
            "search_memory", {"query": "banco vetorial", "repo": "acme-billing"}
        )
        assert res.is_error is False
        hit = res.structured_content["hits"][0]
        assert hit["kind"] == "decision"
        assert hit["status"] == "active"
        assert hit["id"] == "D-acme-003"
        SearchResponse.model_validate(res.structured_content)

    run_with(seeded, body)


def test_get_handoff_acme_main(seeded: Services) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool("get_handoff", {"repo": "acme-billing", "branch": "main"})
        assert res.is_error is False
        h = Handoff.model_validate(res.structured_content)
        assert h.markdown is not None and h.markdown.startswith("# Handoff — acme-billing@main")
        assert h.token_estimate <= 4000
        assert res.structured_content["recently_superseded"][0]["decision_id"] == "D-acme-001"

    run_with(seeded, body)


def test_list_sessions_and_context(seeded: Services) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool("list_sessions", {"repo": "acme-billing", "limit": 5})
        assert res.is_error is False
        out = ListSessionsOutput.model_validate(res.structured_content)
        assert 0 < len(out.sessions) <= 5
        sid = next(s.session_id for s in out.sessions if s.active_messages > 0)
        ctx = await client.call_tool("get_session_context", {"session_id": sid, "window": 4})
        assert ctx.is_error is False
        msgs = SessionContextOutput.model_validate(ctx.structured_content).messages
        assert 0 < len(msgs) <= 4 and all(m.is_active_branch for m in msgs)

    run_with(seeded, body)


def test_memory_status(seeded: Services) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool("memory_status", {})
        st = MemoryStatus.model_validate(res.structured_content)
        assert st.daemon == "up" and st.sessions_main == 150 and st.files_error == 0

    run_with(seeded, body)


def test_remember_decision_supersedes(writable: Services) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool(
            "remember",
            {
                "text": "Usar pgvector como banco vetorial: o Postgres já está em produção",
                "repo": "acme-billing",
                "kind": "decision",
                "topic": "vector-store",
                "title": "Usar pgvector como banco vetorial",
                "supersedes": ["D-acme-003"],
            },
        )
        assert res.is_error is False
        out = RememberOutput.model_validate(res.structured_content)
        assert out.status == "active" and out.superseded == ["D-acme-003"]
        h = await client.call_tool("get_handoff", {"repo": "acme-billing", "branch": "main"})
        assert h.structured_content["active_decisions"][0]["decision_id"] == out.id
        assert h.structured_content["recently_superseded"][0]["decision_id"] == "D-acme-003"

    run_with(writable, body)


@pytest.mark.parametrize(
    ("tool", "args", "code"),
    [
        ("search_memory", {"query": "banco vetorial", "repo": "nao-existe"}, "REPO_NOT_FOUND"),
        ("get_session_context", {"session_id": "codex:nada"}, "SESSION_NOT_FOUND"),
        ("remember", {"text": "x", "repo": "acme-billing", "kind": "decision"}, "INVALID_ARGUMENT"),
    ],
)
def test_tool_errors_carry_codes(
    seeded: Services, tool: str, args: dict[str, Any], code: str
) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool(tool, args)
        assert res.is_error is True
        payload = parse_tool_error(res.content[0].text)  # type: ignore[union-attr]
        assert payload is not None and payload["code"] == code

    run_with(seeded, body)


def test_invalid_arguments_rejected(seeded: Services) -> None:
    async def body(client: Client) -> None:
        assert (await client.call_tool("search_memory", {"query": "x"})).is_error is True
        assert (
            await client.call_tool("search_memory", {"query": "ok", "limit": 99})
        ).is_error is True
        assert (await client.call_tool("get_handoff", {"max_tokens": 100})).is_error is True

    run_with(seeded, body)
