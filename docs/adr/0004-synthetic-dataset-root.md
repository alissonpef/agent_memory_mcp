# ADR-0004: Keep Synthetic Dataset at `datasets/synthetic/v1/`

- **Status:** Accepted
- **Date:** 2026-12-20

## Context

The repository standard limits the root directory to `src/`, `tests/`, `web/`, `configs/`, `docs/`, `docker/`, `scripts/`, `third_party/`, and `.github/`, recommending small committed fixtures under `tests/fixtures/` and runtime data under ignored `data/`.

`memkeep` maintains a deterministic synthetic corpus (`datasets/synthetic/v1/`) hashed by `MANIFEST.json` and mounted read-only by `docker/compose.yaml` (`demo` profile), evaluated by `memkeep eval all`, and verified byte-for-byte by `tests/repro/test_dataset_determinism.py`.

## Decision

Keep `datasets/synthetic/v1/` versioned at the repository root as a documented exception rather than duplicating it under `tests/fixtures/`.

- All files in `datasets/synthetic/v1/` are strictly synthetic (no real transcripts or raw secrets, verified by `test_no_raw_secrets_committed`).
- `.gitattributes` marks `datasets/** -text` so `MANIFEST.json` SHA-256 hashes remain byte-identical across platforms.
- `.dockerignore` excludes `datasets/` from the runtime image; only `docker/compose.yaml` mounts it read-only for the demo stack.

## Consequences

- `ci.yml`, `eval-nightly.yml`, `docker/compose.yaml`, tests, and docs share a single canonical path.
- `ruff` excludes `datasets/` so fixture JSONL/DB files are not altered by linters.
