# ADR-0002: Core Does Not Depend on Docker

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

`memkeep` reads host agent histories (`~/.claude`, `~/.codex`, `~/.gemini`, Antigravity) and watches them in real time via `watchdog`. On Windows 11 / Docker Desktop (WSL2), bind mounts require cross-OS path translation and do not reliably propagate host filesystem events into Linux containers. Running stdio MCP via `docker run -i` also adds startup latency and registration complexity.

## Decision

The primary installation is native (`uv tool install .`, Python 3.12). Docker Compose (`docker/compose.yaml`) is **optional** and restricted to:
- `demo`: Web UI and MCP HTTP server over `datasets/synthetic/v1/` (never mounting host user homes);
- `mlflow`: experiment tracking UI;
- `ollama`: optional local LLM service (`llm` profile).

## Consequences

- CI runs unit and integration suites natively across OS targets.
- `docker/Dockerfile` and `docker/compose.yaml` mount only the synthetic dataset.
