"""Regression tests for the library behaviors verified in Phase 0 (docs/formats/libraries.md)."""

from __future__ import annotations

from pathlib import Path

import anyio
import chromadb
from chromadb.config import Settings
from detect_secrets.plugins.high_entropy_strings import Base64HighEntropyString
from mcp.server import MCPServer
from pydantic import BaseModel

from mcp import Client


class _Out(BaseModel):
    hits: list[str]
    degraded: bool = False


def test_mcp_pydantic_return_becomes_output_schema() -> None:
    srv = MCPServer("memkeep-contract")

    @srv.tool()
    async def search_memory(query: str, limit: int = 2) -> _Out:
        """Search."""
        return _Out(hits=[query] * limit)

    async def run() -> None:
        async with Client(srv) as client:
            tools = (await client.list_tools()).tools
            assert tools[0].output_schema is not None
            assert set(tools[0].output_schema["properties"]) == {"hits", "degraded"}
            ok = await client.call_tool("search_memory", {"query": "x", "limit": 2})
            assert ok.is_error is False
            assert ok.structured_content == {"hits": ["x", "x"], "degraded": False}
            bad = await client.call_tool("search_memory", {"query": 5})
            assert bad.is_error is True

    anyio.run(run)


def test_chroma_cosine_configuration(tmp_path: Path) -> None:
    client = chromadb.PersistentClient(
        path=str(tmp_path / "chroma"), settings=Settings(anonymized_telemetry=False)
    )
    col = client.get_or_create_collection(
        "chunks__hash8__v1", configuration={"hnsw": {"space": "cosine"}}, embedding_function=None
    )
    col.add(
        ids=["a", "b"],
        embeddings=[[1.0, 0, 0, 0, 0, 0, 0, 0], [0, 1.0, 0, 0, 0, 0, 0, 0]],
        metadatas=[{"repo_id": "r1", "is_active": True}, {"repo_id": "r1", "is_active": False}],
    )
    res = col.query(
        query_embeddings=[[2.0, 0, 0, 0, 0, 0, 0, 0]],
        n_results=2,
        where={"$and": [{"repo_id": "r1"}, {"is_active": True}]},
    )
    assert res["ids"] == [["a"]]
    # cosine distance ignores the norm: same direction => distance 0
    assert abs(res["distances"][0][0]) < 1e-6


def test_detect_secrets_line_api() -> None:
    line = 'token = "' + "".join(chr(65 + (i * 7) % 26) + str(i % 10) for i in range(20)) + '"'
    found = Base64HighEntropyString(limit=4.5).analyze_line(
        filename="x.txt", line=line, line_number=1
    )
    secrets = list(found)
    assert secrets
    assert secrets[0].secret_value in line
    assert secrets[0].type
