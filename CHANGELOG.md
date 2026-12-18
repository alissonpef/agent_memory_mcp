# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Standardized repository configuration (`.editorconfig`, `.dockerignore`, `AGENTS.md`, `CLAUDE.md`, `CHANGELOG.md`, `docs/architecture.md`).
- Poe the Poet task runner (`format`, `lint`, `typecheck`, `test`, `audit`, `check`) and `[dependency-groups] dev`.

### Changed
- Translated codebase, web UI, tests, and documentation to English.
- Standardized `ruff`, `mypy` (strict), `pytest`, `coverage`, `vulture`, and `deptry` settings in `pyproject.toml`.
- Updated GitHub Actions CI workflow to run `uv run poe check` and `pre-commit` hooks.

### Fixed
- Resolved poison leakage in search and evaluation smoke gates.
- Fixed synthetic dataset determinism test and web UI status page test.
