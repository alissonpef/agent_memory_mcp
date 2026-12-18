"""Synthetic dataset helpers: deterministic fake secrets and dataset loading.

Committed dataset files only hold placeholders ``{{SECRET:<type>:<n>}}``. Real-format fake
values are produced at test time (seed + HMAC), because GitHub push protection blocks
realistic secrets in commits.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLACEHOLDER_RE = re.compile(r"\{\{SECRET:([a-z0-9_]+):(\d+)\}\}")
DEFAULT_KEY = b"memkeep-synthetic-v1-secrets"

SECRET_TYPES: tuple[str, ...] = (
    "aws_access_key",
    "github_pat",
    "github_fine_grained",
    "openai_key",
    "anthropic_key",
    "google_api_key",
    "slack_bot_token",
    "stripe_secret",
    "jwt",
    "pem_private_key",
    "db_url",
    "dotenv_assignment",
    "azure_connection_string",
    "npm_token",
    "pypi_token",
    "twilio_api_key",
    "sendgrid_api_key",
    "discord_bot_token",
    "telegram_bot_token",
    "generic_high_entropy",
)
# Types whose rendering spans several lines (never planted inside double-encoded JSON).
MULTILINE_TYPES = frozenset({"pem_private_key"})

_ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
_URLSAFE = _ALNUM + "_-"
_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_HEX = "0123456789abcdef"
_DIGITS = "0123456789"
_B64 = _ALNUM + "+/"


class _Stream:
    """Deterministic byte stream: HMAC-SHA256(key, label || counter)."""

    def __init__(self, key: bytes, label: str) -> None:
        self._key = key
        self._label = label.encode()
        self._counter = 0
        self._buf = b""

    def _byte(self) -> int:
        if not self._buf:
            self._buf = hmac.new(
                self._key, self._label + self._counter.to_bytes(8, "big"), hashlib.sha256
            ).digest()
            self._counter += 1
        b, self._buf = self._buf[0], self._buf[1:]
        return b

    def chars(self, alphabet: str, n: int) -> str:
        out: list[str] = []
        limit = 256 - (256 % len(alphabet))
        while len(out) < n:
            b = self._byte()
            if b < limit:
                out.append(alphabet[b % len(alphabet)])
        return "".join(out)

    def mixed(self, alphabet: str, n: int) -> str:
        """Chars from ``alphabet`` guaranteed to mix upper, lower and digits (high entropy)."""
        while True:
            s = self.chars(alphabet, n)
            if (
                any(c.isupper() for c in s)
                and any(c.islower() for c in s)
                and sum(c.isdigit() for c in s) >= 2
            ):
                return s


def secret_material(secret_type: str, n: int, key: bytes = DEFAULT_KEY) -> tuple[str, str]:
    """Return ``(rendered_text, sensitive_value)`` for placeholder ``{{SECRET:type:n}}``.

    ``sensitive_value`` is the part that must never be persisted (for URLs/assignments it is
    the password/value; for tokens it equals the rendered text).
    """
    s = _Stream(key, f"{secret_type}:{n}")
    t = secret_type
    if t == "aws_access_key":
        v = "AKIA" + s.chars(_B32, 16)
        return v, v
    if t == "github_pat":
        v = "ghp_" + s.mixed(_ALNUM, 36)
        return v, v
    if t == "github_fine_grained":
        v = "github_pat_" + s.mixed(_ALNUM, 22) + "_" + s.mixed(_ALNUM, 59)
        return v, v
    if t == "openai_key":
        v = "sk-proj-" + s.mixed(_URLSAFE, 74) + "T3BlbkFJ" + s.mixed(_URLSAFE, 74)
        return v, v
    if t == "anthropic_key":
        v = "sk-ant-api03-" + s.mixed(_URLSAFE, 93) + "AA"
        return v, v
    if t == "google_api_key":
        v = "AIza" + s.mixed(_URLSAFE, 35)
        return v, v
    if t == "slack_bot_token":
        v = f"xoxb-{s.chars(_DIGITS, 12)}-{s.chars(_DIGITS, 13)}-{s.mixed(_ALNUM, 24)}"
        return v, v
    if t == "stripe_secret":
        v = "sk_live_" + s.mixed(_ALNUM, 24)
        return v, v
    if t == "jwt":
        header = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
        claims = json.dumps(
            {"sub": s.chars(_DIGITS, 10), "tenant": s.chars(_HEX, 8), "iat": 1764500000 + n}
        )
        payload = base64.urlsafe_b64encode(claims.encode()).decode().rstrip("=")
        v = f"{header}.{payload}.{s.mixed(_URLSAFE, 43)}"
        return v, v
    if t == "pem_private_key":
        body = "\n".join(s.chars(_B64, 64) for _ in range(6))
        v = f"-----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY-----"
        return v, body.splitlines()[2]
    if t == "db_url":
        pwd = s.mixed(_ALNUM, 18)
        if n % 2:
            return f"mysql://ledger_admin:{pwd}@10.20.0.15:3306/ledger", pwd
        return f"postgresql://app_user:{pwd}@db.internal.acme:5432/billing", pwd
    if t == "dotenv_assignment":
        names = ("PAYMENT_WEBHOOK_SECRET", "INTERNAL_API_TOKEN", "SMTP_PASSWORD", "SIGNING_KEY")
        val = s.mixed(_ALNUM, 32)
        return f"{names[n % len(names)]}={val}", val
    if t == "azure_connection_string":
        acct = s.mixed(_B64, 86) + "=="
        return (
            "DefaultEndpointsProtocol=https;AccountName=nimbusstore;"
            f"AccountKey={acct};EndpointSuffix=core.windows.net",
            acct,
        )
    if t == "npm_token":
        v = "npm_" + s.mixed(_ALNUM, 36)
        return v, v
    if t == "pypi_token":
        v = "pypi-AgEIcHlwaS5vcmc" + s.mixed(_URLSAFE, 70)
        return v, v
    if t == "twilio_api_key":
        v = "SK" + s.chars(_HEX, 32)
        return v, v
    if t == "sendgrid_api_key":
        v = f"SG.{s.mixed(_URLSAFE, 22)}.{s.mixed(_URLSAFE, 43)}"
        return v, v
    if t == "discord_bot_token":
        v = f"M{s.mixed(_URLSAFE, 25)}.{s.mixed(_URLSAFE, 6)}.{s.mixed(_URLSAFE, 38)}"
        return v, v
    if t == "telegram_bot_token":
        v = f"{s.chars('123456789', 1)}{s.chars(_DIGITS, 9)}:AA{s.mixed(_URLSAFE, 33)}"
        return v, v
    if t == "generic_high_entropy":
        v = s.mixed(_ALNUM, 40)
        return v, v
    raise ValueError(f"unknown secret type: {secret_type}")


def placeholder(secret_type: str, n: int) -> str:
    return f"{{{{SECRET:{secret_type}:{n}}}}}"


def _json_escape(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)[1:-1]


def materialize_text(text: str, json_escape: bool = True, key: bytes = DEFAULT_KEY) -> str:
    def repl(m: re.Match[str]) -> str:
        rendered, _ = secret_material(m.group(1), int(m.group(2)), key)
        return _json_escape(rendered) if json_escape else rendered

    return PLACEHOLDER_RE.sub(repl, text)


def materialize_tree(src: Path, dst: Path, key: bytes = DEFAULT_KEY) -> None:
    """Copy ``src`` to ``dst`` replacing every placeholder in JSON/JSONL text files."""
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    for f in dst.rglob("*"):
        if not f.is_file() or f.suffix == ".db":
            continue
        try:
            text = f.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            continue
        if "{{SECRET:" in text:
            f.write_bytes(materialize_text(text, json_escape=True, key=key).encode("utf-8"))


def all_sensitive_values(planted: list[dict[str, Any]], key: bytes = DEFAULT_KEY) -> list[str]:
    out = []
    for p in planted:
        _, value = secret_material(p["type"], int(p["n"]), key)
        out.append(value)
    return out


@dataclass(frozen=True)
class SyntheticDataset:
    root: Path

    @property
    def homes(self) -> Path:
        return self.root / "homes"

    def _jsonl(self, name: str) -> list[dict[str, Any]]:
        path = self.root / name
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    def golden_queries(self) -> list[dict[str, Any]]:
        return self._jsonl("golden_queries.jsonl")

    def golden_decisions(self) -> list[dict[str, Any]]:
        return self._jsonl("golden_decisions.jsonl")

    def planted_secrets(self) -> list[dict[str, Any]]:
        return self._jsonl("planted_secrets.jsonl")

    def negatives(self) -> list[dict[str, Any]]:
        return self._jsonl("negatives.jsonl")

    def poison_tokens(self) -> list[dict[str, Any]]:
        return self._jsonl("poison_tokens.jsonl")

    def manifest(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads((self.root / "MANIFEST.json").read_text("utf-8"))
        return data


def iter_dataset_files(root: Path) -> Iterator[Path]:
    for f in sorted(root.rglob("*")):
        if f.is_file() and f.name != "MANIFEST.json":
            yield f


def resolve_json_path(obj: Any, path: list[Any]) -> Any:
    cur = obj
    for p in path:
        cur = cur[p]
    return cur
