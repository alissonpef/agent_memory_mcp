"""``memkeep mcp``: light stdio MCP server that forwards every tool to the daemon (ADR-001).

1. Find the daemon (``<data_dir>/daemon.json`` or ``server.port``) and its token.
2. If it does not answer, start it (``memkeep serve --detach``) and wait up to 15 s.
3. If it is still down, serve in **degraded read-only mode**: lexical search over SQLite
   ``mode=ro`` (safe next to a writer thanks to WAL), ``degraded: true`` in every answer, and
   ``remember`` fails with ``DAEMON_UNAVAILABLE``.

The shim's own cwd is the agent's working directory, so it is sent as ``cwd`` when the caller
named neither ``repo`` nor ``cwd``. Nothing here prints to stdout: stdout is the MCP channel.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

import httpx
from pydantic import BaseModel

from memkeep.backend import LocalBackend
from memkeep.config import Settings
from memkeep.daemon import DB_FILE, build_services, read_state
from memkeep.logging_setup import configure_logging
from memkeep.mcp_server.tools import Backend, build_server
from memkeep.models.decisions_api import (
    ConsolidateOutput,
    DecisionHistoryInput,
    DecisionHistoryOutput,
    ListDecisionsInput,
    ListDecisionsOutput,
    ReviewDecisionInput,
    ReviewDecisionOutput,
)
from memkeep.models.handoff import Handoff, HandoffInput
from memkeep.models.search import SearchMemoryInput, SearchResponse
from memkeep.models.tools import (
    ListSessionsInput,
    ListSessionsOutput,
    MemkeepToolError,
    MemoryStatus,
    RememberInput,
    RememberOutput,
    SessionContextInput,
    SessionContextOutput,
)
from memkeep.web.security import read_token

log = logging.getLogger(__name__)

AUTOSTART_TIMEOUT_S = 15.0
M = TypeVar("M", bound=BaseModel)


def daemon_url(settings: Settings) -> str:
    state = read_state(settings.resolved_data_dir) or {}
    port = int(state.get("port") or settings.server.port)
    return f"http://127.0.0.1:{port}"


HTTP_OK = 200
HTTP_BAD_REQUEST = 400


class HttpBackend:
    """``Backend`` over the daemon's REST API (same Pydantic payloads as ``LocalBackend``)."""

    def __init__(
        self,
        base_url: str,
        token: str | None,
        *,
        cwd: str | None = None,
        timeout_s: float = 60.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        headers = {"authorization": f"Bearer {token}"} if token else {}
        self.client = httpx.Client(
            base_url=base_url,
            headers=headers,
            timeout=timeout_s,
            trust_env=False,
            transport=transport,
        )
        self.cwd = cwd

    def ping(self, timeout_s: float = 1.0) -> bool:
        try:
            return self.client.get("/api/health", timeout=timeout_s).status_code == HTTP_OK
        except httpx.HTTPError:
            return False

    def close(self) -> None:
        self.client.close()

    def _params(self, model: BaseModel, *, with_cwd: bool = True) -> dict[str, Any]:
        data = model.model_dump(mode="json", exclude_none=True)
        if (
            with_cwd
            and self.cwd
            and not data.get("repo")
            and not data.get("cwd")
            and "cwd" in type(model).model_fields
        ):
            data["cwd"] = self.cwd
        return {k: v for k, v in data.items() if v != []}

    def _send(self, method: str, path: str, out: type[M], **kw: Any) -> M:
        try:
            resp = self.client.request(method, path, **kw)
        except httpx.HTTPError as exc:
            raise ConnectionError(type(exc).__name__) from exc
        if resp.status_code >= HTTP_BAD_REQUEST:
            try:
                body = resp.json()
            except ValueError:
                body = {}
            code = body.get("code") if isinstance(body, dict) else None
            if code:
                raise MemkeepToolError(
                    code, str(body.get("message", "")), list(body.get("candidates") or [])
                )
            raise MemkeepToolError("INTERNAL", f"daemon answered HTTP {resp.status_code}")
        return out.model_validate(resp.json())

    def search(self, req: SearchMemoryInput) -> SearchResponse:
        return self._send("GET", "/api/search", SearchResponse, params=self._params(req))

    def handoff(self, req: HandoffInput) -> Handoff:
        params = self._params(req)
        if req.branch is None:
            params["branch"] = ""  # explicit "all branches" (query strings have no null)
        return self._send("GET", "/api/handoff", Handoff, params=params)

    def list_sessions(self, req: ListSessionsInput) -> ListSessionsOutput:
        return self._send("GET", "/api/sessions", ListSessionsOutput, params=self._params(req))

    def session_context(self, req: SessionContextInput) -> SessionContextOutput:
        params = self._params(req, with_cwd=False)
        params.pop("session_id", None)
        return self._send(
            "GET", f"/api/sessions/{req.session_id}", SessionContextOutput, params=params
        )

    def status(self) -> MemoryStatus:
        return self._send("GET", "/api/status", MemoryStatus)

    def remember(self, inp: RememberInput) -> RememberOutput:
        body = inp.model_dump(mode="json", exclude_none=True)
        if self.cwd and not body.get("repo") and not body.get("cwd"):
            body["cwd"] = self.cwd
        return self._send("POST", "/api/memories", RememberOutput, json=body)

    def list_decisions(self, req: ListDecisionsInput) -> ListDecisionsOutput:
        return self._send("GET", "/api/decisions", ListDecisionsOutput, params=self._params(req))

    def decision_history(self, req: DecisionHistoryInput) -> DecisionHistoryOutput:
        if req.decision_id:
            return self._send(
                "GET", f"/api/decisions/{req.decision_id}/history", DecisionHistoryOutput
            )
        params = self._params(req)
        topic = params.pop("topic")
        return self._send(
            "GET", f"/api/decisions/topic/{topic}/history", DecisionHistoryOutput, params=params
        )

    def consolidate_async(
        self, repo: str | None = None, session_id: str | None = None, limit: int | None = None
    ) -> ConsolidateOutput:
        body = {"repo": repo, "session_id": session_id, "limit": limit}
        return self._send(
            "POST", "/api/consolidate", ConsolidateOutput, json={k: v for k, v in body.items() if v}
        )

    def review_decision(self, inp: ReviewDecisionInput) -> ReviewDecisionOutput:
        body = inp.model_dump(mode="json", exclude_none=True)
        body.pop("review_id")
        return self._send("POST", f"/api/review/{inp.review_id}", ReviewDecisionOutput, json=body)


class FailoverBackend:
    """Daemon first; if it goes away mid-session, answer from the read-only fallback."""

    def __init__(self, primary: HttpBackend | None, fallback: Callable[[], Any]) -> None:
        self.primary = primary
        self._fallback_factory = fallback
        self._fallback: Any = None

    def _degraded(self) -> Any:
        if self._fallback is None:
            self._fallback = self._fallback_factory()
        return self._fallback

    def _run(self, call: Callable[[Backend], M]) -> M:
        if self.primary is not None:
            try:
                return call(self.primary)
            except ConnectionError:
                log.warning("daemon unreachable; switching to degraded read-only mode")
                self.primary = None
        return call(cast(Backend, self._degraded()))

    def search(self, req: SearchMemoryInput) -> SearchResponse:
        return self._run(lambda b: b.search(req))

    def handoff(self, req: HandoffInput) -> Handoff:
        return self._run(lambda b: b.handoff(req))

    def list_sessions(self, req: ListSessionsInput) -> ListSessionsOutput:
        return self._run(lambda b: b.list_sessions(req))

    def session_context(self, req: SessionContextInput) -> SessionContextOutput:
        return self._run(lambda b: b.session_context(req))

    def status(self) -> MemoryStatus:
        return self._run(lambda b: b.status())

    def remember(self, inp: RememberInput) -> RememberOutput:
        return self._run(lambda b: b.remember(inp))

    def list_decisions(self, req: ListDecisionsInput) -> ListDecisionsOutput:
        return self._run(lambda b: b.list_decisions(req))

    def decision_history(self, req: DecisionHistoryInput) -> DecisionHistoryOutput:
        return self._run(lambda b: b.decision_history(req))

    def review_decision(self, inp: ReviewDecisionInput) -> ReviewDecisionOutput:
        return self._run(lambda b: b.review_decision(inp))


class _Unavailable:
    """Degraded mode without an index on disk yet: every tool says so."""

    def __getattr__(self, name: str) -> Callable[..., Any]:
        def fail(*_: Any) -> Any:
            raise MemkeepToolError(
                "DAEMON_UNAVAILABLE", "the daemon is down and no index exists yet"
            )

        return fail


def degraded_backend(settings: Settings, cwd: str | None) -> Any:
    if not (settings.resolved_data_dir / DB_FILE).exists():
        return _Unavailable()
    services = build_services(settings, read_only=True)
    return LocalBackend(services, fallback_cwd=cwd or "", degraded=True)


def spawn_daemon(argv: list[str], log_path: Path) -> subprocess.Popen[bytes]:
    """Start ``memkeep serve`` detached from this process (and from the agent's console)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    out = log_path.open("ab")
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": out,
        "stderr": out,
        "close_fds": True,
    }
    cmd = [sys.executable, "-m", "memkeep", *argv]
    if sys.platform != "win32":
        return cast(
            "subprocess.Popen[bytes]",
            subprocess.Popen(cmd, start_new_session=True, **kwargs),  # noqa: S603  # fixed sys.executable -m memkeep
        )
    flags = (
        subprocess.CREATE_NEW_PROCESS_GROUP
        | subprocess.DETACHED_PROCESS
        | subprocess.CREATE_NO_WINDOW
    )
    try:
        # Leave the client's Job Object (if it allows it) so the daemon outlives this shim.
        return cast(
            "subprocess.Popen[bytes]",
            subprocess.Popen(  # noqa: S603  # fixed sys.executable -m memkeep
                cmd, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **kwargs
            ),
        )
    except OSError:
        # The job forbids breakaway (e.g. KILL_ON_JOB_CLOSE without BREAKAWAY_OK): the daemon then
        # lives as long as the client keeps this shim; the next shim starts it again (D-028).
        return cast(
            "subprocess.Popen[bytes]",
            subprocess.Popen(cmd, creationflags=flags, **kwargs),  # noqa: S603  # fixed sys.executable -m memkeep
        )


def wait_for(probe: Callable[[], bool], timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if probe():
            return True
        time.sleep(0.25)
    return probe()


def connect(
    settings: Settings, *, autostart: bool, serve_argv: list[str], cwd: str | None
) -> FailoverBackend:
    data_dir = settings.resolved_data_dir
    http = HttpBackend(daemon_url(settings), read_token(data_dir), cwd=cwd)
    up = http.ping()
    if not up and autostart:
        spawn_daemon(serve_argv, data_dir / "logs" / "daemon.log")
        up = wait_for(lambda: _refresh(http, settings), AUTOSTART_TIMEOUT_S)
    if not up:
        log.warning("daemon unavailable; serving in degraded read-only mode")
        http.close()
        return FailoverBackend(None, lambda: degraded_backend(settings, cwd))
    return FailoverBackend(http, lambda: degraded_backend(settings, cwd))


def _refresh(http: HttpBackend, settings: Settings) -> bool:
    """Ping the port the daemon announced; once it answers, (re)read its token. The token must
    be read *after* the ping: on Windows a connect to a port that is not listening yet blocks
    for a while, and the daemon may create the token and start listening during that wait."""
    url = daemon_url(settings)
    if str(http.client.base_url).rstrip("/") != url:
        http.client.base_url = httpx.URL(url)
    if not http.ping():
        return False
    token = read_token(settings.resolved_data_dir)
    if token:
        http.client.headers["authorization"] = f"Bearer {token}"
    return True


def run_stdio(
    settings: Settings,
    *,
    autostart: bool = True,
    serve_argv: list[str] | None = None,
    v1: bool = True,
) -> None:
    configure_logging("WARNING", stream=sys.stderr, json_format=settings.log.json_format)
    cwd = str(Path.cwd())
    backend = connect(settings, autostart=autostart, serve_argv=serve_argv or ["serve"], cwd=cwd)
    build_server(backend, v1=v1).run("stdio")
