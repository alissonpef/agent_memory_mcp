"""Chat clients with structured output: Ollama (local, default), Gemini (opt-in), Fake (tests).

LangChain is used only here, as the chat adapter (``with_structured_output``), per the PRD
architecture table. Every client returns ``(parsed, Usage)`` and maps provider throttling
(HTTP 429 / RESOURCE_EXHAUSTED) to ``RateLimitedError``. Callers go through
``llm.gateway.LlmGateway``, which applies the provider policy, the rate limiter and the audit.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel

from memkeep.llm.ratelimit import RateLimitedError

GEMINI_KEY_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY")


@dataclass
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None


class LlmOutputError(RuntimeError):
    """The model answered, but not with a valid instance of the requested schema."""


class ChatClient(Protocol):
    provider: str
    model: str

    def structured[T: BaseModel](
        self, schema: type[T], system: str, user: str
    ) -> tuple[T, Usage]: ...


def _usage(raw: Any) -> Usage:
    meta = getattr(raw, "usage_metadata", None) or {}
    return Usage(meta.get("input_tokens"), meta.get("output_tokens"))


def _parsed[T: BaseModel](schema: type[T], out: Any) -> T:
    if not isinstance(out, dict) or out.get("parsing_error") is not None:
        raise LlmOutputError(f"invalid structured output for {schema.__name__}")
    parsed = out.get("parsed")
    if isinstance(parsed, dict):
        parsed = schema.model_validate(parsed)
    if not isinstance(parsed, schema):
        raise LlmOutputError(f"invalid structured output for {schema.__name__}")
    return parsed


HTTP_TOO_MANY_REQUESTS = 429


def is_rate_limit(exc: BaseException) -> bool:
    """HTTP 429 / RESOURCE_EXHAUSTED from any client layer (classification only, never logged)."""
    for e in (exc, exc.__cause__, exc.__context__):
        if e is None:
            continue
        if (
            getattr(e, "code", None) == HTTP_TOO_MANY_REQUESTS
            or getattr(e, "status_code", None) == HTTP_TOO_MANY_REQUESTS
        ):
            return True
        if "RESOURCE_EXHAUSTED" in str(getattr(e, "status", "")) or "429" in type(e).__name__:
            return True
    return False


def _retry_after(exc: BaseException) -> float:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) or {}
    try:
        return float(headers.get("retry-after") or headers.get("Retry-After") or 0)
    except (TypeError, ValueError):
        return 0.0


# Every structured answer here (candidates, a relation, a short summary) is far below this.
MAX_OUTPUT_TOKENS = 1536


class OllamaChat:
    provider = "ollama"

    def __init__(
        self,
        model: str,
        base_url: str,
        *,
        timeout_s: float = 180,
        max_tokens: int = MAX_OUTPUT_TOKENS,
    ) -> None:
        from langchain_ollama import (  # noqa: PLC0415  # optional [llm] extra loaded lazily
            ChatOllama,
        )

        self.model = model
        self._llm = ChatOllama(
            model=model,
            base_url=base_url,
            temperature=0,
            num_ctx=8192,
            num_predict=max_tokens,  # a looping model must not hold the queue forever
            client_kwargs={"timeout": timeout_s},
        )

    def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> tuple[T, Usage]:
        runnable = self._llm.with_structured_output(schema, method="json_schema", include_raw=True)
        try:
            out = runnable.invoke([("system", system), ("human", user)])
        except Exception as exc:
            if is_rate_limit(exc):
                raise RateLimitedError("provider", _retry_after(exc)) from None
            raise
        return _parsed(schema, out), _usage(out.get("raw") if isinstance(out, dict) else None)


class GeminiChat:
    provider = "gemini"

    def __init__(self, model: str, *, api_key: str | None = None, timeout_s: float = 120) -> None:
        from langchain_google_genai import (  # noqa: PLC0415  # optional [llm] extra loaded lazily
            ChatGoogleGenerativeAI,
        )

        key = api_key or next((os.environ[k] for k in GEMINI_KEY_ENV if os.environ.get(k)), None)
        if not key:
            raise RuntimeError("set GEMINI_API_KEY to use llm.provider = 'gemini'")
        self.model = model
        # retries stay with memkeep (rate limiter + checkpoint), not inside the client
        self._llm = ChatGoogleGenerativeAI(
            model=model, api_key=key, temperature=0, retries=0, request_timeout=timeout_s
        )

    def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> tuple[T, Usage]:
        runnable = self._llm.with_structured_output(schema, method="json_schema", include_raw=True)
        try:
            out = runnable.invoke([("system", system), ("human", user)])
        except Exception as exc:
            if is_rate_limit(exc):
                raise RateLimitedError("provider", _retry_after(exc)) from None
            raise
        return _parsed(schema, out), _usage(out.get("raw") if isinstance(out, dict) else None)


FakeResponse = (
    dict[str, Any] | BaseModel | BaseException | Callable[[type[BaseModel], str, str], Any]
)


class FakeChat:
    """Scripted client for tests: each call consumes the next response.

    A response may be a dict (validated against the requested schema), a model instance, an
    exception to raise (e.g. ``RateLimitedError`` to simulate HTTP 429) or a callable
    ``(schema, system, user) -> dict | model``.
    """

    def __init__(
        self, responses: Iterable[FakeResponse], *, provider: str = "fake", model: str = "fake"
    ) -> None:
        self.provider = provider
        self.model = model
        self._responses = list(responses)
        self.calls: list[tuple[str, str]] = []  # (schema name, user text)

    def push(self, *responses: FakeResponse) -> None:
        self._responses.extend(responses)

    def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> tuple[T, Usage]:
        self.calls.append((schema.__name__, user))
        if not self._responses:
            raise RuntimeError("FakeChat: no scripted response left")
        r = self._responses.pop(0)
        if isinstance(r, BaseException):
            raise r
        if callable(r) and not isinstance(r, BaseModel):
            r = r(schema, system, user)
        if isinstance(r, BaseModel):
            r = r.model_dump()
        return schema.model_validate(r), Usage(len(user) // 4, len(json.dumps(r)) // 4)


def make_fake_chat_model(responses: Iterable[str | dict[str, Any]]) -> Any:
    """A LangChain chat model that replays ``responses`` in order (fixture ``fake_chat_model``).

    Dict responses are serialized to JSON, mimicking a model asked for structured output.
    """
    from langchain_core.language_models.fake_chat_models import (  # noqa: PLC0415  # optional [llm] extra
        GenericFakeChatModel,
    )
    from langchain_core.messages import (  # noqa: PLC0415  # optional [llm] extra
        AIMessage,
    )

    msgs = [
        AIMessage(content=r if isinstance(r, str) else json.dumps(r, ensure_ascii=False))
        for r in responses
    ]
    return GenericFakeChatModel(messages=iter(msgs))
