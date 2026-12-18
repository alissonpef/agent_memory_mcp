# MVP Benchmarks (Phase 1)

This document records synthetic baseline numbers measured on 2026-12-14 (Windows 11, Python 3.12, CPU-only, on-disk Chroma) over `datasets/synthetic/v1/homes` (128 files, 3.8 MB, 7,235 messages, 918 chunks, 898 active) across 200 golden queries (`--repeat 5`, 1,000 samples per mode, `via: in-process`):

- **fake:** deterministic `HashEmbedder`;
- **e5:** `intfloat/multilingual-e5-small`, batch size 8.

```bash
uv run memkeep ingest --full --homes datasets/synthetic/v1/homes --data-dir .tmp/mvp --embedder fake --profile --json
uv run memkeep bench latency --data-dir .tmp/mvp --embedder fake --queries datasets/synthetic/v1/golden_queries.jsonl --mode hybrid --repeat 5 --json
uv run memkeep bench handoff --data-dir .tmp/mvp --embedder fake --repeat 5 --json
uv run memkeep bench memory --data-dir .tmp/mvp --embedder fake --repo acme-billing --json
```

| Metric | Target | fake | e5 (CPU) |
|---|---|---|---|
| Ingestion: parse + redaction + chunks (`profile.ingest_s`) | — | 2.5 s (1.54 MB/s) | 1.9 s (2.02 MB/s) |
| Embeddings for 898 chunks (`profile.embed_s`) | — | 3.4 s | 78.2 s |
| Peak RAM during `ingest --full` with embeddings | <= 1,536 MB | 116 MB | 1,430 MB |
| Hybrid search p50 / p95 | <= 120 / <= 300 ms | 9.4 / 12.5 ms | 28.3 / 38.9 ms |
| Lexical search p50 / p95 | — | 2.7 / 4.8 ms | — |
| Semantic search p50 / p95 | — | — | 23.9 / 30.2 ms |
| `get_handoff` p50 / p95 (16 repo x branch scopes, 80 samples) | p95 <= 800 ms | 1.5 / 3.6 ms | 1.3 / 2.0 ms |
| RSS with index and embedder loaded (`bench memory`) | <= 700 MB (idle daemon) | 113 MB | **1,290 MB (not met)** |

Notes:
- Idle RSS with in-process `torch` + `e5-small` is ~1.2 GB due to base imports, XLM-R tokenizer (~320 MB), and fp32 weights (~450 MB). Using `embedding.provider = "ollama"` avoids loading `torch` inside the daemon process.
- All queries succeeded (`errors: {}`). See [docs/guides/mcp_setup.md](../guides/mcp_setup.md) for MCP registration instructions.
