"""Settings (pydantic-settings). Precedence: CLI/init > ``MEMKEEP_*`` env > TOML file > defaults.

The defaults mirror ``configs/default.toml`` (a test keeps both in sync).
"""

from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from memkeep.paths import default_config_file, default_data_dir

DEFAULT_ANTIECHO_PATTERN = (
    r"(?i)(^|[_.:/])(mcp__memkeep__|mcp_memkeep_|memkeep__|memkeep\.|memkeep/)"
    r"|^memkeep[_:](search_memory|get_handoff|list_sessions|get_session_context|"
    r"memory_status|remember|list_decisions|get_decision_history|review_decision)$"
)


class LogConfig(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    json_format: bool = True  # one JSON object per line, never any transcript content


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8765


class SourcesConfig(BaseModel):
    claude_code: bool = True
    codex: bool = True
    gemini_cli: bool = True
    antigravity: bool = True  # v1: contract validated (D-031)
    extra_roots: list[str] = Field(default_factory=list)
    poll_interval_s: float = 60
    debounce_s: float = 2


class IngestConfig(BaseModel):
    index_thinking: bool = False
    max_tool_result_chars: int = 4000
    chunk_max_tokens: int = 450
    live_session_idle_min: int = 30
    antiecho_pattern: str = DEFAULT_ANTIECHO_PATTERN


class EmbeddingConfig(BaseModel):
    provider: Literal["sentence_transformers", "ollama", "fake"] = "sentence_transformers"
    model: str = "intfloat/multilingual-e5-small"
    device: str = "auto"
    batch_size: int = 8  # encode batch; 8 beats 32 on CPU in speed and peak RAM (D-030)


class SearchConfig(BaseModel):
    rrf_k: int = 60
    w_lex: float = 1.0
    w_dense: float = 1.0
    n_lex: int = 50
    n_dense: int = 50
    rerank: Literal["auto", "on", "off"] = "auto"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_top_m: int = 20
    rerank_budget_ms: int = 1200
    bm25_weights: tuple[float, float, float] = (2.0, 1.0, 1.5)


class LlmConfig(BaseModel):
    provider: Literal["ollama", "gemini", "fake"] = "ollama"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b-instruct"
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_fallback_model: str = "gemini-3.1-flash-lite"
    gemini_rpm: int = 8
    gemini_rpd: int = 250
    gemini_tpm: int = 120000


class PrivacyConfig(BaseModel):
    offline: bool = False
    default_repo_confidential: bool = True


_toml_path: ContextVar[Path | None] = ContextVar("memkeep_toml_path", default=None)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MEMKEEP_", env_nested_delimiter="__", extra="ignore"
    )

    data_dir: Path | None = None
    server: ServerConfig = Field(default_factory=ServerConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    ingest: IngestConfig = Field(default_factory=IngestConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    log: LogConfig = Field(default_factory=LogConfig)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,  # noqa: ARG003  # pydantic-settings hook signature
        file_secret_settings: PydanticBaseSettingsSource,  # noqa: ARG003  # pydantic-settings hook signature
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
        toml = _toml_path.get()
        if toml is not None and toml.is_file():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=toml))
        return tuple(sources)

    @property
    def resolved_data_dir(self) -> Path:
        return self.data_dir if self.data_dir is not None else default_data_dir()


def _deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        elif v is not None:
            out[k] = v
    return out


def load_settings(
    config_file: Path | None = None, overrides: dict[str, Any] | None = None
) -> Settings:
    """Load settings from TOML + env, then apply CLI ``overrides`` (nested dict)."""
    path = config_file if config_file is not None else default_config_file()
    token = _toml_path.set(path)
    try:
        return Settings(**_deep_merge({}, overrides or {}))
    finally:
        _toml_path.reset(token)
