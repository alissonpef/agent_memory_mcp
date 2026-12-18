"""llm/: provider policy (RNF-11), persistent rate limiter, audited gateway, clients."""

from __future__ import annotations

import random
import string
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel

from memkeep.config import Settings, load_settings
from memkeep.daemon import Services
from memkeep.llm.gateway import LlmCallError, LlmGateway
from memkeep.llm.policy import PolicyBlockedError, RepoPolicy, choose_provider
from memkeep.llm.providers import FakeChat, GeminiChat, LlmOutputError, _parsed, is_rate_limit
from memkeep.llm.ratelimit import Limits, RateLimitedError, RateLimiter
from memkeep.models.guards import RedactedText
from memkeep.models.tools import MemkeepToolError


class Answer(BaseModel):
    value: str


def _settings(**llm: Any) -> Settings:
    offline = llm.pop("offline", False)
    return load_settings(None, {"llm": llm, "privacy": {"offline": offline}})


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 14, 23, 58, 30, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


# ------------------------------------------------------------------ policy


def test_policy_matrix() -> None:
    open_repo = RepoPolicy("r", is_confidential=False, allow_cloud_llm=True)
    gem = _settings(provider="gemini", ollama_model="qwen")
    assert choose_provider(gem, open_repo).is_cloud is True
    for repo, reason in (
        (RepoPolicy("r"), "confidential"),
        (RepoPolicy("r", is_confidential=False, allow_cloud_llm=False), "allow_cloud_llm"),
    ):
        with pytest.raises(PolicyBlockedError) as exc:
            choose_provider(gem, repo)
        assert exc.value.code == "CLOUD_LLM_BLOCKED" and reason in exc.value.reason
    with pytest.raises(PolicyBlockedError, match="offline"):
        choose_provider(_settings(provider="gemini", offline=True), open_repo)

    local = choose_provider(_settings(provider="ollama", ollama_model="qwen"), RepoPolicy("r"))
    assert (local.provider, local.model, local.is_cloud) == ("ollama", "qwen", False)
    remote = _settings(
        provider="ollama", ollama_model="q", ollama_base_url="http://10.0.0.5:11434", offline=True
    )
    with pytest.raises(PolicyBlockedError, match="loopback"):
        choose_provider(remote, RepoPolicy("r"))
    with pytest.raises(MemkeepToolError) as exc2:
        choose_provider(_settings(provider="ollama", ollama_model=""), RepoPolicy("r"))
    assert exc2.value.code == "INVALID_ARGUMENT"
    assert choose_provider(_settings(provider="fake"), RepoPolicy(None)).provider == "fake"


# ------------------------------------------------------------------ rate limiter


def test_rate_limiter_windows_persist_and_roll_over(
    services_factory: Callable[..., Services],
) -> None:
    db = services_factory().db
    clock = Clock()
    lim = RateLimiter(db, "gemini:m", Limits(rpm=2, rpd=3, tpm=1000), clock=clock)
    lim.acquire(10)
    lim.acquire(10)
    with pytest.raises(RateLimitedError) as exc:
        lim.acquire(10)
    assert exc.value.scope == "rpm" and 0 < exc.value.retry_after_s <= 30
    clock.now += timedelta(minutes=1)  # 23:59:30, same UTC day
    # a fresh instance reads the persisted counters (daemon restart)
    lim2 = RateLimiter(db, "gemini:m", Limits(rpm=2, rpd=3, tpm=1000), clock=clock)
    lim2.acquire(10)
    with pytest.raises(RateLimitedError) as exc:
        lim2.acquire(10)
    assert exc.value.scope == "rpd" and exc.value.retry_after_s <= 30
    assert lim2.usage() == {"rpm": 1, "tpm": 10, "rpd": 3}
    clock.now += timedelta(minutes=1)  # next UTC day
    lim2.acquire(10)
    assert lim2.usage()["rpd"] == 1
    with pytest.raises(RateLimitedError) as exc:
        lim2.acquire(5000)
    assert exc.value.scope == "tpm"
    assert lim2.usage()["rpm"] == 1  # a refused call reserves nothing


# ------------------------------------------------------------------ gateway


def _gateway(svc: Services, settings: Settings, **clients: Any) -> tuple[LlmGateway, Clock]:
    clock = Clock()
    return LlmGateway(settings, svc.db, clients=clients, clock=clock), clock


def _repo(svc: Services, repo_id: str, *, confidential: bool, cloud: bool) -> None:
    svc.db.execute(
        "INSERT INTO repos(repo_id, name, is_confidential, allow_cloud_llm, created_at)"
        " VALUES (?,?,?,?,?)",
        (repo_id, repo_id, int(confidential), int(cloud), "2026-12-14T00:00:00.000Z"),
    )


def _calls(svc: Services) -> list[tuple[Any, ...]]:
    return [
        tuple(r)
        for r in svc.db.query(
            "SELECT provider, purpose, is_cloud, repo_id, status FROM llm_calls ORDER BY id"
        )
    ]


def test_gateway_audits_every_outcome_without_content(
    services_factory: Callable[..., Services],
) -> None:
    svc = services_factory()
    _repo(svc, "path:conf", confidential=True, cloud=False)
    _repo(svc, "path:open", confidential=False, cloud=True)
    cloud = FakeChat(
        [{"value": "ok"}, RateLimitedError("provider", 7), ValueError("SECRET-ISH provider text")],
        provider="gemini",
    )
    local = FakeChat([{"value": "local"}])
    gw, _ = _gateway(
        svc, _settings(provider="gemini", ollama_model="qwen"), gemini=cloud, ollama=local
    )
    text = RedactedText.trusted("janela redigida")

    with pytest.raises(PolicyBlockedError):
        gw.complete(Answer, system="s", user=text, purpose="extract", repo_id="path:conf")
    assert (
        gw.complete(Answer, system="s", user=text, purpose="extract", repo_id="path:open").value
        == "ok"
    )
    # provider 429 → falls back to the local model
    assert (
        gw.complete(Answer, system="s", user=text, purpose="judge", repo_id="path:open").value
        == "local"
    )
    with pytest.raises(LlmCallError) as exc:
        gw.complete(Answer, system="s", user=text, purpose="judge", repo_id="path:open")
    assert "SECRET" not in str(exc.value)
    assert _calls(svc) == [
        ("gemini", "extract", 0, "path:conf", "blocked_policy"),
        ("gemini", "extract", 1, "path:open", "ok"),
        ("gemini", "judge", 1, "path:open", "rate_limited"),
        ("ollama", "judge", 0, "path:open", "ok"),
        ("gemini", "judge", 1, "path:open", "error"),
    ]
    cols = {r[1] for r in svc.db.query("PRAGMA table_info(llm_calls)")}
    assert not cols & {"text", "prompt", "content", "response"}


def test_gateway_requires_redacted_text(services_factory: Callable[..., Services]) -> None:
    svc = services_factory()
    gw, _ = _gateway(svc, _settings(provider="fake"), fake=FakeChat([{"value": "x"}]))
    with pytest.raises(TypeError, match="RedactedText"):
        gw.complete(Answer, system="s", user="raw text", purpose="extract", repo_id=None)  # type: ignore[arg-type]
    assert _calls(svc) == []


def test_gateway_local_budget_exhausted_without_fallback_raises(
    services_factory: Callable[..., Services],
) -> None:
    svc = services_factory()
    _repo(svc, "path:open", confidential=False, cloud=True)
    settings = _settings(provider="gemini", gemini_rpm=1, gemini_rpd=1, ollama_model="")
    cloud = FakeChat([{"value": "a"}], provider="gemini")
    gw, _ = _gateway(svc, settings, gemini=cloud)
    text = RedactedText.trusted("t")
    gw.complete(Answer, system="s", user=text, purpose="extract", repo_id="path:open")
    with pytest.raises(RateLimitedError) as exc:
        gw.complete(Answer, system="s", user=text, purpose="extract", repo_id="path:open")
    assert exc.value.scope == "rpd"
    assert [r[2] for r in _calls(svc)] == [1, 0]  # the refused call never left the machine
    assert len(cloud.calls) == 1


# ------------------------------------------------------------------ clients


def test_client_error_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.genai.errors import ClientError

    assert is_rate_limit(ClientError(429, {"error": {"status": "RESOURCE_EXHAUSTED"}}))
    assert not is_rate_limit(ClientError(400, {"error": {"status": "INVALID_ARGUMENT"}}))
    assert not is_rate_limit(ValueError("x"))
    with pytest.raises(LlmOutputError):
        _parsed(Answer, {"parsed": None, "parsing_error": ValueError("bad")})
    assert _parsed(Answer, {"parsed": {"value": "v"}, "parsing_error": None}).value == "v"
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        GeminiChat("gemini-3.5-flash-lite")


def test_ollama_output_is_capped_so_a_looping_model_cannot_hold_the_queue() -> None:
    """Regression: llama3.1:8b once generated >11k tokens in a single call (no `num_predict`)."""
    from memkeep.llm.providers import MAX_OUTPUT_TOKENS, OllamaChat

    chat = OllamaChat("any-model", "http://127.0.0.1:11434")
    assert chat._llm.num_predict == MAX_OUTPUT_TOKENS <= 2048


def test_cloud_call_rescans_text_typed_as_redacted(
    services_factory: Callable[..., Services],
) -> None:
    """A prompt builder can wrap raw text with ``RedactedText.trusted``; the cloud path still
    refuses it, audits the refusal and never calls the provider (the local model is unaffected)."""
    from memkeep.models.guards import ResidualSecretError

    svc = services_factory()
    _repo(svc, "path:open", confidential=False, cloud=True)
    cloud = FakeChat([{"value": "never"}], provider="gemini")
    local = FakeChat([{"value": "local"}])
    gw, _ = _gateway(
        svc, _settings(provider="gemini", ollama_model="qwen"), gemini=cloud, ollama=local
    )
    alphabet = string.ascii_letters + string.digits
    rng = random.Random(7)  # seeded: deterministic, and no secret-shaped literal in the repo
    token = "ghp_" + "".join(rng.choice(alphabet) for _ in range(36))
    leaky = RedactedText.trusted(f"usar o token {token} no deploy")
    with pytest.raises(ResidualSecretError) as exc:
        gw.complete(Answer, system="s", user=leaky, purpose="extract", repo_id="path:open")
    assert token not in str(exc.value)
    assert _calls(svc) == [("gemini", "extract", 0, "path:open", "blocked_policy")]
    assert len(cloud.calls) == 0

    gw_local, _ = _gateway(svc, _settings(provider="ollama", ollama_model="qwen"), ollama=local)
    assert (
        gw_local.complete(
            Answer, system="s", user=leaky, purpose="extract", repo_id="path:open"
        ).value
        == "local"
    )
