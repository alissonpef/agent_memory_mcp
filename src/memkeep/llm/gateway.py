"""The single door to an LLM: policy → redaction guard → rate limit → call → audit.

Every call, refused or not, leaves one row in ``llm_calls`` (provider, model, purpose, repo,
tokens, latency, status) and never any text. ``is_cloud = 1`` means the text actually left the
machine: a call refused by the policy or by the local budget is logged with ``is_cloud = 0``.
On HTTP 429 from the cloud, the call falls back to the local model when one is configured (PRD
5.12); otherwise ``RateLimitedError`` reaches the caller, which checkpoints and retries later.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from pydantic import BaseModel

from memkeep.config import Settings
from memkeep.llm.policy import (
    PolicyBlockedError,
    ProviderChoice,
    RepoPolicy,
    choose_provider,
    local_choice,
)
from memkeep.llm.providers import ChatClient, FakeChat, GeminiChat, OllamaChat, Usage
from memkeep.llm.ratelimit import Limits, RateLimitedError, RateLimiter
from memkeep.metrics import LLM_CALLS, METRICS
from memkeep.models.guards import (
    RedactedText,
    ResidualSecretError,
    find_residual,
    require_redacted,
)
from memkeep.store.db import Database
from memkeep.timeutil import to_iso

log = logging.getLogger(__name__)

Purpose = str  # 'extract' | 'judge' | 'handoff_summary' | 'eval_judge'


class LlmCallError(RuntimeError):
    """The provider failed (not throttling, not policy). Carries only the exception type."""


@dataclass(frozen=True)
class CallTarget:
    """Routing and audit target passed to ``LlmGateway.complete``."""

    purpose: Purpose
    repo_id: str | None = None
    local_only: bool = False


@dataclass(frozen=True)
class _AuditRecord:
    choice: ProviderChoice | None
    target: CallTarget
    status: str
    sent: bool = False
    usage: Usage | None = None
    latency_ms: int | None = None


def estimate_tokens(*texts: str) -> int:
    return math.ceil(sum(len(t) for t in texts) / 4)


def repo_policy(db: Database, repo_id: str | None) -> RepoPolicy:
    if repo_id is None:
        return RepoPolicy(None)
    row = db.query_one(
        "SELECT is_confidential, allow_cloud_llm FROM repos WHERE repo_id = ?", (repo_id,)
    )
    if row is None:
        return RepoPolicy(repo_id)
    return RepoPolicy(repo_id, bool(row["is_confidential"]), bool(row["allow_cloud_llm"]))


class LlmGateway:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        *,
        clients: Mapping[str, ChatClient] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.db = db
        self.clock = clock
        self._clients: dict[str, ChatClient] = dict(clients or {})
        llm = settings.llm
        self.limiter = RateLimiter(
            db,
            f"gemini:{llm.gemini_model}",
            Limits(rpm=llm.gemini_rpm, rpd=llm.gemini_rpd, tpm=llm.gemini_tpm),
            clock=clock,
        )

    # ------------------------------------------------------------------ clients
    def _client(self, choice: ProviderChoice) -> ChatClient:
        key = f"{choice.provider}:{choice.model}"
        client = self._clients.get(key) or self._clients.get(choice.provider)
        if client is None:
            if choice.provider == "ollama":
                client = OllamaChat(choice.model, self.settings.llm.ollama_base_url)
            elif choice.provider == "gemini":
                client = GeminiChat(choice.model)
            else:
                client = FakeChat([])
            self._clients[key] = client
        return client

    # ------------------------------------------------------------------ audit
    def _audit(self, entry: _AuditRecord) -> None:
        choice, target = entry.choice, entry.target
        provider = choice.provider if choice else self.settings.llm.provider
        model = choice.model if choice else self._configured_model()
        METRICS.inc(LLM_CALLS, provider=provider, purpose=target.purpose, status=entry.status)
        usage = entry.usage
        self.db.execute(
            """INSERT INTO llm_calls(provider, model, purpose, is_cloud, repo_id, input_tokens,
                   output_tokens, latency_ms, status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                provider,
                model,
                target.purpose,
                int(bool(choice and choice.is_cloud and entry.sent)),
                target.repo_id,
                usage.input_tokens if usage else None,
                usage.output_tokens if usage else None,
                entry.latency_ms,
                entry.status,
                to_iso(self.clock()),
            ),
        )

    def _configured_model(self) -> str:
        llm = self.settings.llm
        return {"gemini": llm.gemini_model, "ollama": llm.ollama_model or "?"}.get(
            llm.provider, llm.provider
        )

    # ------------------------------------------------------------------ calls
    def complete[T: BaseModel](
        self,
        schema: type[T],
        *,
        system: str,
        user: RedactedText,
        target: CallTarget,
    ) -> T:
        """One structured call for ``target``; never returns unvalidated output."""
        text = str(require_redacted(user))
        policy = repo_policy(self.db, target.repo_id)
        try:
            choice = (
                local_choice(self.settings)
                if target.local_only
                else choose_provider(self.settings, policy)
            )
        except PolicyBlockedError:
            self._audit(_AuditRecord(None, target, "blocked_policy"))
            raise
        if choice.is_cloud:
            # Re-scan even RedactedText before any cloud call leaves the machine (RNF-11).
            residual = find_residual(text)
            if residual:
                self._audit(_AuditRecord(None, target, "blocked_policy"))
                raise ResidualSecretError(residual)
            try:
                self.limiter.acquire(estimate_tokens(system, text))
            except RateLimitedError as exc:
                self._audit(_AuditRecord(choice, target, "rate_limited"))
                return self._fallback_or_raise(exc, schema, system, text, target)
        try:
            return self._call(choice, schema, system, text, target)
        except RateLimitedError as exc:
            if choice.is_cloud:
                return self._fallback_or_raise(exc, schema, system, text, target)
            raise

    def _call[T: BaseModel](
        self,
        choice: ProviderChoice,
        schema: type[T],
        system: str,
        text: str,
        target: CallTarget,
    ) -> T:
        client = self._client(choice)
        t0 = time.perf_counter()
        try:
            parsed, usage = client.structured(schema, system, text)
        except RateLimitedError:
            ms = int((time.perf_counter() - t0) * 1000)
            self._audit(_AuditRecord(choice, target, "rate_limited", sent=True, latency_ms=ms))
            raise
        except Exception as exc:  # noqa: BLE001  # convert provider failures to typed LlmCallError
            ms = int((time.perf_counter() - t0) * 1000)
            self._audit(_AuditRecord(choice, target, "error", sent=True, latency_ms=ms))
            log.warning("llm call failed: %s %s", choice.provider, type(exc).__name__)
            raise LlmCallError(type(exc).__name__) from None
        ms = int((time.perf_counter() - t0) * 1000)
        self._audit(_AuditRecord(choice, target, "ok", sent=True, usage=usage, latency_ms=ms))
        return parsed

    def _fallback_or_raise[T: BaseModel](
        self,
        exc: RateLimitedError,
        schema: type[T],
        system: str,
        text: str,
        target: CallTarget,
    ) -> T:
        if not self.settings.llm.ollama_model:
            raise exc
        local = ProviderChoice("ollama", self.settings.llm.ollama_model, is_cloud=False)
        return self._call(local, schema, system, text, target)
