# AGENTS.md

## Non-negotiable rules
- Python 3.12 (`requires-python = ">=3.12,<3.13"`), managed with `uv` (`uv sync --locked`).
- Run `uv run poe check` before finishing any code change; never silence `ruff`, `mypy`, or `pytest` without documented justification.
- Everything (code, identifiers, comments, docstrings, docs, commit messages) must be in English.
- Never commit secrets, real user transcripts, or unredacted data. Secret redaction runs before persistence.
- Runtime must work offline (`--offline` / loopback-only); cloud LLM is opt-in per non-confidential repository only.
- Use Conventional Commits (`feat`, `fix`, `chore`, `refactor`, `ci`, `docs`, `perf`, `build`).

## Context pointers
- Architecture & module boundaries: `docs/architecture.md`
- Architecture Decision Records: `docs/adr/`
- Development & CLI usage: `README.md`
- Typed configuration: `src/memkeep/config.py` and `configs/default.toml`
