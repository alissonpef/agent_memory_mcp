# ADR-0003: Local Default LLM (Ollama); Cloud Gemini Only via Double Opt-In on Redacted Text

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

`memkeep` indexes real engineering conversations containing source code, paths, and occasionally secrets. Free-tier cloud APIs may prohibit submitting confidential or sensitive data, and the project operates at zero monetary cost.

## Decision

- The default LLM provider for decision consolidation is **local Ollama** (`llm.provider = "ollama"`).
- Cloud Gemini (`gemini-3.5-flash-lite`, fallback `gemini-3.1-flash-lite`) requires **double opt-in**:
  1. `llm.provider = "gemini"` in settings;
  2. `allow_cloud_llm = 1` on the repository, permitted only when `is_confidential = 0` (enforced by a SQLite `CHECK` constraint). Every repository defaults to `is_confidential = 1`; requesting Gemini on a confidential repository raises `CLOUD_LLM_BLOCKED`.
- Cloud providers only ever receive `RedactedText` windows validated against residual secrets.
- Cloud usage is bounded by a persistent SQLite token bucket (`rpm=8`, `rpd=250`, `tpm=120000`) and audited in `llm_calls`.
- `--offline` activates `netguard`, blocking all non-loopback network connections.
- Search, handoff (extractive mode), and core MVP workflows do not require an LLM.

## Consequences

- Without Ollama installed, consolidation degrades cleanly to heuristics and marks runs as `degraded`.
- Automated tests use scripted fake chat models and mark live provider tests with `needs_ollama` / `needs_gemini`.
