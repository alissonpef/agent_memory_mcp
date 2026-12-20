# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Added `SECURITY.md` with private vulnerability reporting instructions.
- Added `docs/adr/0004-synthetic-dataset-root.md` documenting the root `datasets/synthetic/v1/` exception.

### Changed
- Standardized repository layout, tooling (`poethepoet`, `ruff`, `mypy --strict`, `vulture`, `deptry`, `pip-audit`), CI workflow, and documentation in English.
- Regenerated `datasets/synthetic/v1/` with `memkeep` anti-echo tool prefixes to fix determinism and poison isolation checks.
- Extracted `config_resource_dir` into `memkeep.config_resources` and moved `Services` type imports under `TYPE_CHECKING` to eliminate runtime import cycles.
- Typed `FailoverBackend._run` against the `Backend` protocol in `stdio_shim.py` (removing 9 `# type: ignore` comments) and pinned `docker/Dockerfile` base/uv image versions.

### Fixed
- Anchored runtime ignore rules (`/models/`, `/data/`, etc.) in `.gitignore` so `src/memkeep/models/` is properly tracked by Git instead of ignored.
- Documented `HF_HOME`, `HF_HUB_CACHE`, and `LOCALAPPDATA` in `.env.example`, and removed stale `AGENTS.md`/`CLAUDE.md` references from `README.md`.

## [0.1.0] - 2026-12-14

### Added
- Local-first unified memory daemon (`memkeep serve`), stdio MCP shim (`memkeep mcp`), hybrid lexical + dense search with optional cross-encoder reranking, extractive/LLM handoff, and decision consolidation.
- Secret redaction pipeline (`gitleaks` rules + `detect-secrets` + entropy) and offline `netguard`.
- Web UI (FastAPI + Jinja2 + HTMX) and Prometheus `/api/metrics`.
