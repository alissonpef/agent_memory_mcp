"""HTML pages (PRD 5.8, MVP: ``/``, ``/search``, ``/sessions/{id}``), Jinja2 + vendored HTMX.

Every value is autoescaped: transcript text is untrusted and must never become markup.
"""

from __future__ import annotations

import json
import queue
import threading
from html import escape
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

from memkeep import __version__
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import ListSessionsInput, MemkeepToolError, SessionContextInput
from memkeep.search.service import search_progress
from memkeep.web.routes_ui_manage import (
    PageRenderer,
    register_governance_routes,
    register_schedule_routes,
)
from memkeep.web.security import COOKIE_NAME, token_matches

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.autoescape = True
SSE_HEARTBEAT_S = 10


def _render_page(request: Request, name: str, **ctx: Any) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(request, name, {"version": __version__, **ctx})


def _execute_search(
    backend: Any,
    params: dict[str, Any],
    repos: list[dict[str, Any]],
) -> tuple[Any, str | None, bool]:
    repo = params["repo"]
    is_global = repo == "__all__" or (not repo and len(repos) > 1)
    if not params["q"] or params["start"]:
        return None, None, is_global
    try:
        req = SearchMemoryInput(
            query=params["q"],
            repo=None if is_global else (repo or None),
            all_repos=is_global,
            branch=params["branch"] or None,
            limit=params["limit"],
            mode=params["mode"],
            agents=[params["agent"]] if params["agent"] else [],
        )
        return backend.search(req), None, is_global
    except MemkeepToolError as exc:
        if exc.code == "REPO_AMBIGUOUS":
            return None, "Select a repository to search.", is_global
        if exc.code == "REPO_NOT_FOUND":
            return None, "Repository not found. Choose another and try again.", is_global
        return None, f"Could not complete search ({exc.code}).", is_global
    except ValidationError:
        return (
            None,
            "Check the search query (2 to 500 characters) and result count (1 to 50).",
            is_global,
        )


def _render_search(
    backend: Any,
    render: PageRenderer,
    request: Request,
    params: dict[str, Any],
) -> HTMLResponse:
    repos = backend.repos()
    repo_names = {r["repo_id"]: r["name"] for r in repos}
    result, error, is_global = _execute_search(backend, params, repos)
    name = "search_results.html" if request.headers.get("hx-request") else "search.html"
    repo = params["repo"]
    return render(
        request,
        name,
        q=params["q"],
        repo=repo or ("__all__" if not repo and len(repos) > 1 else ""),
        branch=params["branch"] or "",
        limit=params["limit"],
        mode=params["mode"],
        agent=params["agent"],
        start=params["start"],
        repos=repos,
        branches=backend.branches(None if is_global or not repo else repo),
        repo_names=repo_names,
        result=result,
        error=error,
    )


def _register_core_pages(ui: APIRouter, backend: Any, token: str, render: PageRenderer) -> None:
    @ui.get("/login")
    def login(request: Request) -> Response:
        if not token_matches(request.query_params.get("token"), token):
            return HTMLResponse(
                "<h1>401</h1><p>Open the web interface with <code>memkeep ui</code>.</p>", 401
            )
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE_NAME, token, httponly=True, samesite="strict", path="/")
        return resp

    @ui.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        return render(request, "index.html", status=backend.status(), repos=backend.repos())

    @ui.get("/status", response_class=HTMLResponse)
    def status_page(request: Request) -> HTMLResponse:
        return render(request, "status.html", status=backend.status(), ops=backend.ops_summary())

    @ui.get("/status/fragment", response_class=HTMLResponse)
    def status_fragment(request: Request) -> HTMLResponse:
        return render(
            request, "status_fragment.html", status=backend.status(), ops=backend.ops_summary()
        )

    @ui.get("/usage", response_class=HTMLResponse)
    def usage_page(  # noqa: PLR0913, PLR0917  # FastAPI query parameters
        request: Request,
        granularity: Literal["hour", "day", "week", "month"] = "day",
        repo: str = "",
        agent: str = "",
        model: str = "",
        sidechains: str = "1",
    ) -> HTMLResponse:
        include_sidechains = sidechains != "0"
        report = backend.token_usage(
            granularity=granularity,
            repo_id=repo or None,
            agent=agent or None,
            model=model or None,
            include_sidechains=include_sidechains,
        )
        max_bucket = max((row["total_tokens"] for row in report["series"]), default=0)
        return render(
            request,
            "usage.html",
            report=report,
            max_bucket=max_bucket,
            repos=backend.repos(),
            granularity=granularity,
            repo=repo,
            agent=agent,
            model=model,
            include_sidechains=include_sidechains,
        )

    @ui.get("/ui/branches", response_class=HTMLResponse)
    def ui_branches(repo: str = "", branch: str = "") -> HTMLResponse:
        opts = ['<option value="">all branches</option>']
        for b in backend.branches(None if repo in ("", "__all__") else repo):
            sel = " selected" if b == branch else ""
            opts.append(f'<option value="{escape(b)}"{sel}>{escape(b)}</option>')
        options = "".join(opts)
        return HTMLResponse(
            f'<select aria-label="Branch" name="branch" id="branch-select">{options}</select>'
        )


def _register_search_pages(ui: APIRouter, backend: Any, render: PageRenderer) -> None:
    @ui.get("/search", response_class=HTMLResponse)
    def search(  # noqa: PLR0913, PLR0917  # FastAPI query parameters
        request: Request,
        q: str = "",
        repo: str | None = None,
        branch: str | None = None,
        limit: int = 20,
        mode: Literal["hybrid", "lexical"] = "hybrid",
        agent: Literal["", "claude_code", "codex", "gemini_cli", "antigravity", "manual"] = "",
        start: bool = False,
    ) -> HTMLResponse:
        return _render_search(
            backend,
            render,
            request,
            {
                "q": q,
                "repo": repo,
                "branch": branch,
                "limit": limit,
                "mode": mode,
                "agent": agent,
                "start": start,
            },
        )

    @ui.get("/ui/search-progress")
    def search_with_progress(  # noqa: PLR0913, PLR0917  # FastAPI query parameters
        request: Request,
        q: str = "",
        repo: str | None = None,
        branch: str | None = None,
        limit: int = 20,
        mode: Literal["hybrid", "lexical"] = "hybrid",
        agent: Literal["", "claude_code", "codex", "gemini_cli", "antigravity", "manual"] = "",
    ) -> StreamingResponse:
        events: queue.Queue[dict[str, Any]] = queue.Queue()
        params = {
            "q": q,
            "repo": repo,
            "branch": branch,
            "limit": limit,
            "mode": mode,
            "agent": agent,
            "start": False,
        }

        def work() -> None:
            handle = search_progress.set(
                lambda completed, label: events.put({"completed": completed, "label": label})
            )
            try:
                response = _render_search(backend, render, request, params)
                events.put({"completed": 4, "html": bytes(response.body).decode("utf-8")})
            except Exception:  # noqa: BLE001  # SSE worker reports failure cleanly to client stream
                events.put({"error": "Could not complete search. Please try again."})
            finally:
                search_progress.reset(handle)

        def stream() -> Any:
            threading.Thread(target=work, daemon=True).start()
            yield 'data: {"completed": 0, "label": "Preparing search."}\n\n'
            while True:
                try:
                    event = events.get(timeout=SSE_HEARTBEAT_S)
                except queue.Empty:
                    yield ": waiting\n\n"
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=True)}\n\n"
                if "html" in event or "error" in event:
                    return

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )


def _register_session_pages(ui: APIRouter, backend: Any, render: PageRenderer) -> None:
    @ui.get("/sessions", response_class=HTMLResponse)
    def sessions(
        request: Request, repo: str | None = None, branch: str | None = None
    ) -> HTMLResponse:
        error, out = None, None
        repos = backend.repos()
        if repo or len(repos) <= 1:
            try:
                out = backend.list_sessions(
                    ListSessionsInput(repo=repo or None, branch=branch or None, limit=100)
                )
            except MemkeepToolError as exc:
                error = f"{exc.code}: {exc.message}"
        return render(
            request,
            "sessions.html",
            repo=repo or "",
            branch=branch or "",
            out=out,
            error=error,
            repos=repos,
            branches=backend.branches(repo or None),
        )

    @ui.get("/sessions/{session_id}", response_class=HTMLResponse)
    def session(
        request: Request,
        session_id: str,
        include_discarded: bool = False,
        message: str | None = None,
    ) -> HTMLResponse:
        missing_message = False
        try:
            ctx_req = SessionContextInput(
                session_id=session_id,
                window=40,
                include_discarded=include_discarded,
                around_message_id=message or None,
            )
            try:
                ctx = backend.session_context(ctx_req)
            except MemkeepToolError as exc:
                if not message or exc.code != "INVALID_ARGUMENT":
                    raise
                missing_message = True
                ctx = backend.session_context(
                    ctx_req.model_copy(update={"around_message_id": None})
                )
        except MemkeepToolError as exc:
            return render(request, "error.html", error=f"{exc.code}: {exc.message}")
        return render(
            request,
            "session.html",
            ctx=ctx,
            include_discarded=include_discarded,
            message_id=message,
            missing_message=missing_message,
        )


def build_ui_router(backend: Any, *, token: str) -> APIRouter:
    ui = APIRouter()
    _register_core_pages(ui, backend, token, _render_page)
    _register_search_pages(ui, backend, _render_page)
    _register_session_pages(ui, backend, _render_page)
    register_schedule_routes(ui, backend, _render_page)
    register_governance_routes(ui, backend, _render_page)
    return ui
