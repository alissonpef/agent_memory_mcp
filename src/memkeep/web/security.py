"""Local HTTP hardening (RNF-16): bearer token, Host and Origin checks (anti DNS rebinding).

* The token lives in ``<data_dir>/token`` (created on first use, mode 0600 on POSIX).
* ``Host`` must be a loopback name (``127.0.0.1``, ``localhost``, ``[::1]``), else 400.
* ``Origin``, when present, must be ``http://127.0.0.1:<port>`` or ``http://localhost:<port>``,
  else 403. Browsers always send it on cross-site requests, so a hostile page is refused.
* ``/api/*`` (except ``/api/health``) and ``/mcp`` need ``Authorization: Bearer <token>``;
  the HTML pages accept the ``memkeep_session`` cookie set by ``/login?token=…``.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from pathlib import Path

from starlette.types import ASGIApp, Receive, Scope, Send

TOKEN_FILE = "token"  # noqa: S105  # filename on disk, not a secret
COOKIE_NAME = "memkeep_session"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
PUBLIC_PATHS = ("/api/health", "/login", "/static/")


def load_or_create_token(data_dir: Path) -> str:
    path = data_dir / TOKEN_FILE
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    data_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    if os.name == "posix":
        path.chmod(0o600)
    return token


def read_token(data_dir: Path) -> str | None:
    path = data_dir / TOKEN_FILE
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8").strip() or None


def allowed_origins(port: int) -> set[str]:
    return {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"}


def host_ok(host: str | None) -> bool:
    if not host:
        return False
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in LOOPBACK_HOSTS


def token_matches(given: str | None, token: str) -> bool:
    return bool(given) and hmac.compare_digest(str(given).encode(), token.encode())


def _cookie(headers: dict[str, str], name: str) -> str | None:
    for part in headers.get("cookie", "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


class SecurityMiddleware:
    """Pure ASGI middleware, so it also guards the mounted MCP transport."""

    def __init__(self, app: ASGIApp, *, token: str, port: int) -> None:
        self.app = app
        self.token = token
        self.origins = allowed_origins(port)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])
        }
        path: str = scope.get("path", "")
        if not host_ok(headers.get("host")):
            await _reply(send, 400, "invalid_host")
            return
        origin = headers.get("origin")
        if origin and origin not in self.origins:
            await _reply(send, 403, "invalid_origin")
            return
        if not path.startswith(PUBLIC_PATHS) and not self._authorized(path, headers):
            await _reply(send, 401, "unauthorized", {"www-authenticate": "Bearer"})
            return
        await self.app(scope, receive, send)

    def _authorized(self, path: str, headers: dict[str, str]) -> bool:
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer ") and token_matches(auth[7:].strip(), self.token):
            return True
        if path.startswith(("/api/", "/mcp")):
            return False
        return token_matches(_cookie(headers, COOKIE_NAME), self.token)


async def _reply(send: Send, status: int, code: str, extra: dict[str, str] | None = None) -> None:
    body = json.dumps({"error": code}).encode()
    hdrs = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    hdrs += [(k.encode(), v.encode()) for k, v in (extra or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": hdrs})
    await send({"type": "http.response.body", "body": body})
