"""Redactor engine unit tests (values are generated at test time, never committed)."""

from __future__ import annotations

from memkeep.eval.datasets import PLACEHOLDER_RE as SECRET_PLACEHOLDER_RE
from memkeep.eval.datasets import secret_material
from memkeep.redact.engine import PLACEHOLDER_RE, Redactor


def test_rejected_match_does_not_hide_overlapping_secret() -> None:
    # Regression: "credential ... locally: client_secret=X" first matched generic-api-key on the
    # keyword "credential" (allowlisted), and finditer skipped the inner client_secret=X.
    _, value = secret_material("generic_high_entropy", 20)
    text = f"Use this credential to test locally: client_secret={value} (I'll rotate it later)."
    result = Redactor(salt=b"test").redact(text)
    assert value not in str(result.text)
    assert result.count == 1


def test_placeholders_are_never_redacted() -> None:
    text = 'token = "{{SECRET:github_pat:7}}" and key {{SECRET:aws_access_key:3}}'
    assert Redactor(salt=b"test").find(text) == []
    assert len(SECRET_PLACEHOLDER_RE.findall(text)) == 2
    redacted = str(Redactor(salt=b"test").redact(text).text)
    assert PLACEHOLDER_RE.findall(redacted) == []


def test_redaction_marker_and_fingerprint_are_stable() -> None:
    _, value = secret_material("github_pat", 1)
    r1 = Redactor(salt=b"s").redact(f"export GITHUB_TOKEN={value}")
    r2 = Redactor(salt=b"s").redact(f"GITHUB_TOKEN={value} again")
    assert value not in str(r1.text)
    assert r1.findings[0].fingerprint == r2.findings[0].fingerprint
    assert f"[REDACTED:{r1.findings[0].rule_id}:{r1.findings[0].fingerprint}]" in str(r1.text)
