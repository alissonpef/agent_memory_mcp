"""Secret fingerprints: HMAC-SHA256(secret, local salt) truncated to 8 hex chars."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path

SALT_FILE = "salt"


def load_or_create_salt(data_dir: Path) -> bytes:
    """Read ``<data_dir>/salt`` or create it with 32 random bytes and mode 0600."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / SALT_FILE
    if path.exists():
        return path.read_bytes()
    salt = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(salt)
    return salt


def fingerprint(secret: str, salt: bytes) -> str:
    return hmac.new(salt, secret.encode("utf-8"), hashlib.sha256).hexdigest()[:8]
