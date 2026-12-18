"""Which LLM may see a repository's (redacted) text (PRD 5.12 "Política de provedor", RNF-11).

- Offline ⇒ only Ollama on a loopback address.
- Confidential repo (``is_confidential=1``, the default) ⇒ local only; asking for Gemini is an
  error (``CLOUD_LLM_BLOCKED``), never a silent fallback that would hide the misconfiguration.
- Gemini only when ``llm.provider = "gemini"`` **and** ``repo.allow_cloud_llm = 1`` **and** not
  offline (double opt-in).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

from memkeep.config import Settings
from memkeep.models.tools import MemkeepToolError
from memkeep.netguard import is_loopback

ProviderName = Literal["ollama", "gemini", "fake"]


@dataclass(frozen=True)
class RepoPolicy:
    repo_id: str | None
    is_confidential: bool = True
    allow_cloud_llm: bool = False


@dataclass(frozen=True)
class ProviderChoice:
    provider: ProviderName
    model: str
    is_cloud: bool


class PolicyBlockedError(MemkeepToolError):
    """``CLOUD_LLM_BLOCKED`` with the reason (no content)."""

    def __init__(self, reason: str) -> None:
        super().__init__("CLOUD_LLM_BLOCKED", reason)
        self.reason = reason


def local_choice(settings: Settings) -> ProviderChoice:
    llm = settings.llm
    if llm.provider == "fake":
        return ProviderChoice("fake", "fake", is_cloud=False)
    if not llm.ollama_model:
        raise MemkeepToolError(
            "INVALID_ARGUMENT", "llm.ollama_model is not set (needed for local consolidation)"
        )
    if settings.privacy.offline and not is_loopback(urlparse(llm.ollama_base_url).hostname):
        raise PolicyBlockedError("offline: ollama_base_url is not a loopback address")
    return ProviderChoice("ollama", llm.ollama_model, is_cloud=False)


def choose_provider(settings: Settings, repo: RepoPolicy) -> ProviderChoice:
    """The provider for one call about ``repo``; raises ``PolicyBlockedError`` when the
    configuration asks for the cloud and the repo or offline mode forbids it."""
    if settings.llm.provider != "gemini":
        return local_choice(settings)
    if settings.privacy.offline:
        raise PolicyBlockedError("offline mode forbids cloud LLM providers")
    if repo.is_confidential:
        raise PolicyBlockedError("repository is confidential")
    if not repo.allow_cloud_llm:
        raise PolicyBlockedError("repository has not opted in to cloud LLM (allow_cloud_llm)")
    return ProviderChoice("gemini", settings.llm.gemini_model, is_cloud=True)
