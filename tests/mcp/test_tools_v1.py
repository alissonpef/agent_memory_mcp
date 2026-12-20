"""MCP v1 decision tools (Phase 2, criterion 6): list_decisions, get_decision_history,
review_decision, over the in-process client."""

from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import anyio
import pytest
from mcp.client import Client

from conftest import clone_services, start_pending_review
from memkeep.backend import LocalBackend
from memkeep.daemon import Services
from memkeep.mcp_server.tools import (
    MVP_TOOL_NAMES,
    TOOL_NAMES,
    V1_TOOL_NAMES,
    build_server,
    parse_tool_error,
)
from memkeep.models.decisions_api import (
    DecisionHistoryOutput,
    ListDecisionsOutput,
    ListReviewsOutput,
)

SNAPSHOTS = Path(__file__).parent / "snapshots"


def run_with(svc: Services, body: Callable[[Client], Awaitable[None]]) -> None:
    async def main() -> None:
        async with Client(build_server(LocalBackend(svc, fallback_cwd=""))) as client:
            await body(client)

    anyio.run(main)


@pytest.fixture
def writable(seeded: Services, tmp_path: Path) -> Iterator[Services]:
    svc = clone_services(seeded, tmp_path / "data")
    yield svc
    svc.close()


def test_v1_tools_listed_with_snapshots(seeded: Services) -> None:
    async def body(client: Client) -> None:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert set(tools) == set(TOOL_NAMES) and len(tools) == 9
        assert set(MVP_TOOL_NAMES) | set(V1_TOOL_NAMES) == set(tools)
        for name in V1_TOOL_NAMES:
            t = tools[name]
            path = SNAPSHOTS / f"{name}.input.json"
            if os.environ.get("UPDATE_MCP_SNAPSHOTS") == "1":
                actual = json.dumps(t.input_schema, indent=2, ensure_ascii=False, sort_keys=True)
                path.write_text(actual + "\n", encoding="utf-8", newline="\n")
            assert json.loads(path.read_text(encoding="utf-8")) == t.input_schema, name
            assert t.output_schema is not None and t.description
        assert tools["review_decision"].annotations.read_only_hint is False  # type: ignore[union-attr]
        assert tools["list_decisions"].annotations.read_only_hint is True  # type: ignore[union-attr]

    run_with(seeded, body)


def test_get_decision_history_returns_supersede_chain(seeded: Services) -> None:
    async def body(client: Client) -> None:
        res = await client.call_tool("get_decision_history", {"decision_id": "D-acme-003"})
        assert not res.is_error
        out = DecisionHistoryOutput.model_validate(res.structured_content)
        assert [(i.decision.decision_id, i.decision.status) for i in out.chain] == [
            ("D-acme-001", "superseded"),
            ("D-acme-003", "active"),
        ]
        assert [i.relation for i in out.chain] == ["origin", "supersedes"]
        assert "D-acme-001 --> D-acme-003" in out.mermaid
        assert out.mermaid.startswith("flowchart LR")
        assert out.chain[1].decision.supersedes == ["D-acme-001"]
        assert out.chain[0].decision.superseded_by == "D-acme-003"
        assert out.chain[1].decision.evidence and out.untrusted_content

        # same chain by (repo, topic), and from the older end
        by_topic = await client.call_tool(
            "get_decision_history", {"repo": "acme-billing", "topic": "vector-store"}
        )
        again = DecisionHistoryOutput.model_validate(by_topic.structured_content)
        assert [i.decision.decision_id for i in again.chain] == ["D-acme-001", "D-acme-003"]
        old = await client.call_tool("get_decision_history", {"decision_id": "D-acme-001"})
        assert [
            i.decision.decision_id
            for i in DecisionHistoryOutput.model_validate(old.structured_content).chain
        ] == ["D-acme-001", "D-acme-003"]

    run_with(seeded, body)


def test_list_decisions_filters_by_status_and_topic(seeded: Services) -> None:
    async def body(client: Client) -> None:
        async def ids(**args: str) -> list[str]:
            res = await client.call_tool("list_decisions", {"repo": "acme-billing", **args})
            assert not res.is_error, res
            return [
                d.decision_id
                for d in ListDecisionsOutput.model_validate(res.structured_content).decisions
            ]

        assert "D-acme-003" in await ids() and "D-acme-001" not in await ids()
        assert await ids(status="superseded", topic="vector-store") == ["D-acme-001"]
        both = await ids(status="all", topic="vector-store")
        assert set(both) == {"D-acme-001", "D-acme-003"}
        assert await ids(topic="nonexistent") == []

    run_with(seeded, body)


def test_v1_tool_errors_are_structured(seeded: Services) -> None:
    async def body(client: Client) -> None:
        missing = await client.call_tool("get_decision_history", {"decision_id": "D-nope"})
        assert missing.is_error
        assert (parse_tool_error(str(missing.content[0].text)) or {})[
            "code"
        ] == "DECISION_NOT_FOUND"  # type: ignore[union-attr]
        bad = await client.call_tool("get_decision_history", {})
        assert bad.is_error
        assert (parse_tool_error(str(bad.content[0].text)) or {})["code"] == "INVALID_ARGUMENT"  # type: ignore[union-attr]
        bad_patch = await client.call_tool(
            "review_decision", {"review_id": "R-x", "action": "edit"}
        )
        assert (parse_tool_error(str(bad_patch.content[0].text)) or {})[
            "code"
        ] == "INVALID_ARGUMENT"  # type: ignore[union-attr]
        unknown = await client.call_tool(
            "review_decision", {"review_id": "R-x", "action": "accept"}
        )
        assert (parse_tool_error(str(unknown.content[0].text)) or {})[
            "code"
        ] == "DECISION_NOT_FOUND"  # type: ignore[union-attr]

    run_with(seeded, body)


def test_review_decision_accept_applies_decision(writable: Services) -> None:
    svc = writable
    _, review_id = start_pending_review(svc)

    async def body(client: Client) -> None:
        listed = LocalBackend(svc, fallback_cwd="").list_reviews()
        assert (
            ListReviewsOutput.model_validate(listed.model_dump()).reviews[0].title == "Usar httpx"
        )
        out = await client.call_tool(
            "review_decision", {"review_id": review_id, "action": "accept"}
        )
        assert not out.is_error, out
        data = out.structured_content or {}
        assert data["status"] == "accepted" and data["run_status"] == "done"
        assert data["decision"]["title"] == "Usar httpx" and data["decision"]["status"] == "active"
        listed_after = await client.call_tool(
            "list_decisions", {"repo": "acme-billing", "topic": "http-client"}
        )
        titles = [d["title"] for d in (listed_after.structured_content or {})["decisions"]]
        assert titles == ["Usar httpx"]

    run_with(svc, body)
