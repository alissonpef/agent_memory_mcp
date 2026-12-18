# Library & MCP Integration Contracts

Each contract below is covered by a regression test in `tests/contract/test_library_contracts.py`.

## MCP SDK 2.3.0

- **Source:** [V-run] `mcp==2.3.0` (MIT).
- `MCPServer` + in-process `Client(server)` connect directly without transport.
- **Pydantic -> `outputSchema`:** tools returning a `BaseModel` publish `outputSchema` and return `structured_content`, `content`, and `is_error`.
- Invalid arguments return `is_error = True` with validation details rather than raising client-side exceptions.
- HTTP uses `MCPServer.streamable_http_app(...)` mounted on FastAPI.

## ChromaDB 1.5.9

- **Source:** [V-run] `chromadb==1.5.9` (Apache-2.0).
- Client: `chromadb.PersistentClient(path=..., settings=Settings(anonymized_telemetry=False))`.
- Cosine distance: `configuration={"hnsw": {"space": "cosine"}}`, `embedding_function=None`.
- Compound filters require `where={"$and": [{...}, {...}]}` (single-item `$and` is rejected).

## detect-secrets 1.5.0

- **Source:** [V-run] `detect-secrets==1.5.0` (Apache-2.0).
- Line API: `plugin.analyze_line(filename=..., line=..., line_number=...)` returning `PotentialSecret` objects (`.secret_value`, `.type`).
- Plugins used (`redact/entropy.py`): `Base64HighEntropyString(limit=4.5)`, `HexHighEntropyString(limit=3.0)`, `KeywordDetector()`.

## Stdio MCP Server `cwd`

- **Codex:** uses server `cwd` or falls back to `runtime_context.local_process_cwd()`.
- **Gemini CLI:** inherits CLI working directory unless `mcpServerConfig.cwd` is set.
- **Claude Code:** observed spawning stdio MCP child processes with the project directory `cwd`.
- **Resolution order:** explicit `repo` -> explicit `cwd` -> MCP client roots -> shim `os.getcwd()` -> `REPO_AMBIGUOUS`.

## Anti-Echo Tool Naming

| Agent | Pattern |
|---|---|
| Claude Code | `mcp__<server>__<tool>` |
| Codex | `mcp__<server>__<tool>` |
| Gemini CLI | `mcp_<server>_<tool>` |
| Antigravity | `mcp_<server>_<tool>` |
