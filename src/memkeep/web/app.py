"""``create_app``: FastAPI app of the daemon: REST API, HTML pages, static HTMX and ``/mcp``."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from memkeep import __version__
from memkeep.mcp_server.server_http import build_http_mcp
from memkeep.models.tools import MemkeepToolError
from memkeep.web.routes_api import build_api_router, error_response
from memkeep.web.routes_ui import build_ui_router
from memkeep.web.security import SecurityMiddleware

log = logging.getLogger(__name__)


def safe_frames(exc: BaseException, limit: int = 12) -> str:
    """Where it failed, without the exception message (which may quote transcript text)."""
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)[-limit:]
    return " <- ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in reversed(frames))


class ErrorShield:
    """Unexpected errors become ``500 INTERNAL`` here, logged as frames only. Starlette's own
    500 handler would let the server log the full traceback, exception message included, and
    messages can quote transcript text (logs must never carry content)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:
            log.error("internal error %s at %s", type(exc).__name__, safe_frames(exc))
            if not started:
                body = JSONResponse(
                    {"code": "INTERNAL", "message": type(exc).__name__, "candidates": []}, 500
                )
                await body(scope, receive, send)


def create_app(
    backend: Any,
    *,
    token: str,
    port: int,
    rescan: Callable[[str | None, bool], str] | None = None,
    lifespan_hooks: list[Callable[[], contextlib.AbstractAsyncContextManager[None]]] | None = None,
) -> FastAPI:
    mcp_server, mcp_routes = build_http_mcp(backend, port=port)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(mcp_server.session_manager.run())
            for hook in lifespan_hooks or []:
                await stack.enter_async_context(hook())
            yield

    app = FastAPI(
        title="memkeep", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None
    )
    app.add_middleware(ErrorShield)
    app.add_middleware(SecurityMiddleware, token=token, port=port)

    @app.exception_handler(MemkeepToolError)
    async def _tool_error(_: Request, exc: MemkeepToolError) -> JSONResponse:
        return error_response(exc)

    @app.exception_handler(RequestValidationError)
    async def _invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default 422 echoes the offending input (it may be note text); answer with
        # the tool-error contract instead: field location and message only
        msg = "; ".join(
            f"{'.'.join(map(str, e.get('loc', ())))}: {e.get('msg', '')}" for e in exc.errors()[:5]
        )
        return error_response(MemkeepToolError("INVALID_ARGUMENT", msg or "invalid request"))

    app.include_router(build_api_router(backend, rescan=rescan))
    app.include_router(build_ui_router(backend, token=token))
    app.mount(
        "/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static"
    )
    app.router.routes.extend(mcp_routes)
    return app
