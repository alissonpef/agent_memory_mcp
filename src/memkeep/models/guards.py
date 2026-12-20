"""Redaction guardrail type.

`RedactedText` is a `str` that is known to contain no residual secret according to the
fast, high-precision detector. Every layer after the Redactor (store, embeddings, LLM)
requires it, so raw text cannot reach persistence by accident.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import GetCoreSchemaHandler
from pydantic_core import core_schema


class ResidualSecretError(ValueError):
    """Raised when text that should be redacted still matches a high-precision secret rule."""

    def __init__(self, rule_ids: list[str]) -> None:
        # Never include the matched value: only rule identifiers.
        super().__init__(f"residual secret detected by rules: {sorted(set(rule_ids))}")
        self.rule_ids = rule_ids


_CHECKER_HOLDER: list[Callable[[str], list[str]] | None] = [None]


def set_residual_checker(checker: Callable[[str], list[str]] | None) -> None:
    """Install the function used to look for residual secrets (returns matching rule ids)."""
    _CHECKER_HOLDER[0] = checker


def _get_checker() -> Callable[[str], list[str]]:
    if _CHECKER_HOLDER[0] is None:
        # Lazy import keeps models free of a hard dependency cycle on the redact package.
        from memkeep.redact.engine import default_residual_checker  # noqa: PLC0415  # avoids models <-> redact cycle

        set_residual_checker(default_residual_checker)
    checker = _CHECKER_HOLDER[0]
    if checker is None:
        raise RuntimeError("residual checker failed to initialize")
    return checker


def find_residual(value: str) -> list[str]:
    """Rule ids of the secrets still present in ``value`` (empty list when clean). Unlike
    ``RedactedText.validate`` this always scans, even for a value already typed as redacted."""
    return _get_checker()(value)


class RedactedText(str):
    """A string validated to contain no residual secret.

    Build it only through `Redactor.redact(...).text` or `RedactedText.validate(...)`.
    """

    __slots__ = ()

    @classmethod
    def trusted(cls, value: str) -> RedactedText:
        """Wrap text that was just produced by the Redactor (no re-scan)."""
        return value if isinstance(value, RedactedText) else cls(value)

    @classmethod
    def validate(cls, value: str) -> RedactedText:
        """Scan `value` with the fast detector; raise `ResidualSecretError` if it finds a secret."""
        if isinstance(value, RedactedText):
            return value
        if not isinstance(value, str):
            raise TypeError("RedactedText requires str")
        hits = _get_checker()(value)
        if hits:
            raise ResidualSecretError(hits)
        return cls(value)

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_after_validator_function(
            cls.validate,
            core_schema.str_schema(),
            serialization=core_schema.plain_serializer_function_ser_schema(str),
        )


def require_redacted(value: object) -> RedactedText:
    """Runtime guard for embed/LLM/store entry points."""
    if not isinstance(value, RedactedText):
        raise TypeError("expected RedactedText; run the text through the Redactor first")
    return value
