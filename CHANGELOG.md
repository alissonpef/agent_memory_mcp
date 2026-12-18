# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- Standardized repository layout, tooling (`poethepoet`, `ruff`, `mypy --strict`, `vulture`, `deptry`, `pip-audit`), CI workflow, and documentation in English.
- Regenerated `datasets/synthetic/v1/` with `memkeep` anti-echo tool prefixes to fix determinism and poison isolation checks.

## [0.1.0] - 2026-12-14

### Added
- Local-first unified memory daemon (`memkeep serve`), stdio MCP shim (`memkeep mcp`), hybrid lexical + dense search with optional cross-encoder reranking, extractive/LLM handoff, and decision consolidation.
- Secret redaction pipeline (`gitleaks` rules + `detect-secrets` + entropy) and offline `netguard`.
- Web UI (FastAPI + Jinja2 + HTMX) and Prometheus `/api/metrics`.
