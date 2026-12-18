"""HTML pages (PRD 5.8, MVP: ``/``, ``/search``, ``/sessions/{id}``), Jinja2 + vendored HTMX.

Every value is autoescaped: transcript text is untrusted and must never become markup.
"""

from __future__ import annotations

import json
import queue
import threading
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from memkeep import __version__
from memkeep.agent_catalog import AGENT_NAMES, EFFORTS, PERMISSION_ARGS, PERMISSIONS, agent_models
from memkeep.agent_commands import find_agent_executable
from memkeep.models.decisions_api import (
    DecisionHistoryInput,
    ListDecisionsInput,
    ReviewDecisionInput,
    ReviewPatch,
)
from memkeep.models.search import SearchMemoryInput
from memkeep.models.tools import ListSessionsInput, MemkeepToolError, SessionContextInput
from memkeep.search.service import search_progress
from memkeep.web.security import COOKIE_NAME, token_matches

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
TEMPLATES.env.autoescape = True

SCHEDULE_PROJECT = "COALESCE('repo:' || s.repo_id, 'path:' || NULLIF(s.cwd, ''), 'unknown')"
SCHEDULE_SESSIONS = """
    FROM sessions s LEFT JOIN repos r ON r.repo_id = s.repo_id
    WHERE s.tombstoned = 0 AND s.is_sidechain = 0 AND s.parent_session_id IS NULL
    AND s.format_version != 'placeholder' AND s.agent IN ('codex','claude_code','antigravity')
"""


def build_ui_router(backend: Any, *, token: str) -> APIRouter:
    ui = APIRouter()

    def page(request: Request, name: str, **ctx: Any) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request, name, {"version": __version__, **ctx})

    @ui.get("/login")
    def login(request: Request) -> Response:
        if not token_matches(request.query_params.get("token"), token):
            return HTMLResponse(
                "<h1>401</h1><p>Abra a interface com <code>memkeep ui</code>.</p>", 401
            )
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(COOKIE_NAME, token, httponly=True, samesite="strict", path="/")
        return resp

    @ui.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        return page(request, "index.html", status=backend.status(), repos=backend.repos())

    @ui.get("/status", response_class=HTMLResponse)
    def status_page(request: Request) -> HTMLResponse:
        return page(request, "status.html", status=backend.status(), ops=backend.ops_summary())

    @ui.get("/status/fragment", response_class=HTMLResponse)
    def status_fragment(request: Request) -> HTMLResponse:
        return page(
            request, "status_fragment.html", status=backend.status(), ops=backend.ops_summary()
        )

    @ui.get("/ui/branches", response_class=HTMLResponse)
    def ui_branches(repo: str = "", branch: str = "") -> HTMLResponse:
        from html import escape

        opts = ['<option value="">todas as branches</option>']
        for b in backend.branches(None if repo in ("", "__all__") else repo):
            sel = " selected" if b == branch else ""
            opts.append(f'<option value="{escape(b)}"{sel}>{escape(b)}</option>')
        options = "".join(opts)
        return HTMLResponse(
            f'<select aria-label="Branch" name="branch" id="branch-select">{options}</select>'
        )

    @ui.get("/search", response_class=HTMLResponse)
    def search(
        request: Request,
        q: str = "",
        repo: str | None = None,
        branch: str | None = None,
        limit: int = 20,
        mode: Literal["hybrid", "lexical"] = "hybrid",
        agent: Literal["", "claude_code", "codex", "gemini_cli", "antigravity", "manual"] = "",
        start: bool = False,
    ) -> HTMLResponse:
        result, error = None, None
        repos = backend.repos()
        repo_names = {r["repo_id"]: r["name"] for r in repos}
        # The search form defaults to all repositories; apply the same scope to
        # direct links and the home-page search when no repo was supplied.
        is_global = repo == "__all__" or (not repo and len(repos) > 1)
        if q and not start:
            try:
                req = SearchMemoryInput(
                    query=q,
                    repo=None if is_global else (repo or None),
                    all_repos=is_global,
                    branch=branch or None,
                    limit=limit,
                    mode=mode,
                    agents=[agent] if agent else [],
                )
                result = backend.search(req)
            except MemkeepToolError as exc:
                if exc.code == "REPO_AMBIGUOUS":
                    error = "Escolha um repositório para fazer a busca."
                elif exc.code == "REPO_NOT_FOUND":
                    error = "Repositório não encontrado. Escolha outro e tente novamente."
                else:
                    error = f"Não foi possível concluir a busca ({exc.code})."
            except ValidationError:
                error = (
                    "Confira a busca (2 a 500 caracteres) e a quantidade de resultados (1 a 50)."
                )
        name = "search_results.html" if request.headers.get("hx-request") else "search.html"
        branches = backend.branches(None if is_global or not repo else repo)
        return page(
            request,
            name,
            q=q,
            repo=repo or ("__all__" if not repo and len(repos) > 1 else ""),
            branch=branch or "",
            limit=limit,
            mode=mode,
            agent=agent,
            start=start,
            repos=repos,
            branches=branches,
            repo_names=repo_names,
            result=result,
            error=error,
        )

    @ui.get("/ui/search-progress")
    def search_with_progress(
        request: Request,
        q: str = "",
        repo: str | None = None,
        branch: str | None = None,
        limit: int = 20,
        mode: Literal["hybrid", "lexical"] = "hybrid",
        agent: Literal["", "claude_code", "codex", "gemini_cli", "antigravity", "manual"] = "",
    ) -> StreamingResponse:
        events: queue.Queue[dict[str, Any]] = queue.Queue()

        def work() -> None:
            handle = search_progress.set(
                lambda completed, label: events.put({"completed": completed, "label": label})
            )
            try:
                response = search(request, q, repo, branch, limit, mode, agent)
                events.put({"completed": 4, "html": bytes(response.body).decode("utf-8")})
            except Exception:
                events.put({"error": "Não foi possível concluir a busca. Tente novamente."})
            finally:
                search_progress.reset(handle)

        def stream() -> Any:
            threading.Thread(target=work, daemon=True).start()
            yield 'data: {"completed": 0, "label": "Preparando a busca."}\n\n'
            while True:
                try:
                    event = events.get(timeout=10)
                except queue.Empty:
                    yield ": aguardando\n\n"
                    continue
                yield f"data: {json.dumps(event, ensure_ascii=True)}\n\n"
                if "html" in event or "error" in event:
                    return

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"}
        )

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
        return page(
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
            context_request = SessionContextInput(
                session_id=session_id,
                window=40,
                include_discarded=include_discarded,
                around_message_id=message or None,
            )
            try:
                ctx = backend.session_context(context_request)
            except MemkeepToolError as exc:
                if not message or exc.code != "INVALID_ARGUMENT":
                    raise
                missing_message = True
                ctx = backend.session_context(
                    context_request.model_copy(update={"around_message_id": None})
                )
        except MemkeepToolError as exc:
            return page(request, "error.html", error=f"{exc.code}: {exc.message}")
        return page(
            request,
            "session.html",
            ctx=ctx,
            include_discarded=include_discarded,
            message_id=message,
            missing_message=missing_message,
        )

    async def form(request: Request) -> dict[str, str]:
        raw = (await request.body()).decode("utf-8", errors="replace")
        return {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}

    def schedule_page(
        request: Request, error: str | None = None, draft: dict[str, str] | None = None
    ) -> HTMLResponse:
        scheduler = backend.svc.extra.get("scheduler")
        projects: dict[str, dict[str, Any]] = {}
        for row in backend.svc.db.query(
            f"SELECT {SCHEDULE_PROJECT} AS project, r.name, s.cwd, s.agent, COUNT(*) AS total "
            f"{SCHEDULE_SESSIONS} GROUP BY project, s.agent ORDER BY r.name COLLATE NOCASE, project"
        ):
            name = row["name"] or (Path(row["cwd"]).name if row["cwd"] else "Sem projeto")
            project = projects.setdefault(row["project"], {"name": name, "agents": {}})
            project["agents"][row["agent"]] = row["total"]

        for repo in backend.svc.db.query(
            "SELECT repo_id, name, root_path FROM repos ORDER BY name"
        ):
            key = "repo:" + repo["repo_id"]
            project = projects.setdefault(key, {"name": repo["name"], "agents": {}})
            project["can_create"] = bool(repo["root_path"] and Path(repo["root_path"]).is_dir())

        tasks = scheduler.list() if scheduler else []
        task_groups: dict[str, list[dict[str, Any]]] = {}
        if tasks:
            ids = [task["session_id"] for task in tasks]
            marks = ", ".join("?" for _ in ids)
            names = dict(
                backend.svc.db.query(
                    "SELECT s.session_id, r.name "
                    "FROM sessions s JOIN repos r ON r.repo_id = s.repo_id "
                    f"WHERE s.session_id IN ({marks})",
                    ids,
                )
            )
            for task in tasks:
                name = names.get(task["session_id"]) or Path(task["cwd"]).name
                task_groups.setdefault(name or "Sem projeto", []).append(task)

        offline = backend.svc.settings.privacy.offline
        availability = {agent: bool(find_agent_executable(agent)) for agent in AGENT_NAMES}
        response = page(
            request,
            "schedule.html",
            task_groups=task_groups,
            projects=projects,
            agents=AGENT_NAMES,
            availability=availability,
            efforts=EFFORTS,
            draft=draft or {},
            error=error,
            available=bool(scheduler) and not offline,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @ui.get("/schedule/conversations")
    def schedule_conversations(project: str, agent: str) -> JSONResponse:
        sessions = backend.svc.db.query(
            "SELECT s.session_id, s.title, s.started_at, s.git_branch "
            f"{SCHEDULE_SESSIONS} AND {SCHEDULE_PROJECT} = ? AND s.agent = ? "
            "ORDER BY s.started_at DESC",
            (project, agent),
        )
        return JSONResponse(
            [dict(row) for row in sessions],
            headers={"Cache-Control": "no-store"},
        )

    @ui.get("/schedule/options/{agent}")
    def schedule_options(agent: str) -> JSONResponse:
        if agent not in AGENT_NAMES:
            return JSONResponse({"error": "Agente desconhecido."}, status_code=404)
        executable = find_agent_executable(agent)
        models = (
            agent_models(agent) if executable and not backend.svc.settings.privacy.offline else []
        )
        return JSONResponse(
            {
                "models": models,
                "permissions": [
                    {
                        "value": mode,
                        "label": PERMISSIONS[mode][0],
                        "description": PERMISSIONS[mode][1],
                    }
                    for mode in ("default", *PERMISSION_ARGS[agent])
                ],
            },
            headers={"Cache-Control": "no-store"},
        )

    @ui.get("/schedule", response_class=HTMLResponse)
    def schedule(request: Request) -> HTMLResponse:
        return schedule_page(request)

    @ui.post("/schedule")
    async def schedule_create(request: Request) -> Response:
        data = await form(request)
        scheduler = backend.svc.extra.get("scheduler")
        if not scheduler:
            return schedule_page(request, "O agendador não está ativo neste serviço.")
        try:
            await run_in_threadpool(
                scheduler.create,
                data.get("session_id", ""),
                data.get("prompt", ""),
                data.get("model", ""),
                data.get("effort", ""),
                data.get("run_at", ""),
                data.get("permission", "default"),
                data.get("project", ""),
                data.get("agent", ""),
            )
        except ValueError as exc:
            return await run_in_threadpool(schedule_page, request, str(exc), data)
        return RedirectResponse("/schedule", status_code=303)

    @ui.post("/schedule/{task_id}/cancel")
    def schedule_cancel(task_id: str) -> Response:
        scheduler = backend.svc.extra.get("scheduler")
        if scheduler:
            scheduler.cancel(task_id)
        return RedirectResponse("/schedule", status_code=303)

    @ui.get("/decisions", response_class=HTMLResponse)
    def decisions(
        request: Request,
        repo: str | None = None,
        branch: str | None = None,
        topic: str | None = None,
        status: str = "all",
    ) -> HTMLResponse:
        out, error, groups = None, None, []
        if repo:
            try:
                out = backend.list_decisions(
                    ListDecisionsInput(
                        repo=repo,
                        branch=branch or None,
                        topic=topic or None,
                        status=status if status in ("all", "active", "superseded") else "all",
                        limit=200,
                    )
                )
            except (MemkeepToolError, ValidationError) as exc:
                error = (
                    f"{exc.code}: {exc.message}"
                    if isinstance(exc, MemkeepToolError)
                    else "INVALID_ARGUMENT"
                )
            if out is not None:
                by_topic: dict[str, list[Any]] = {}
                for d in sorted(out.decisions, key=lambda d: d.valid_from):
                    by_topic.setdefault(d.topic, []).append(d)
                groups = sorted(by_topic.items())
        return page(
            request,
            "decisions.html",
            repo=repo or "",
            branch=branch or "",
            topic=topic or "",
            status=status,
            out=out,
            groups=groups,
            error=error,
            repos=backend.repos(),
        )

    @ui.get("/decisions/{decision_id}", response_class=HTMLResponse)
    def decision(request: Request, decision_id: str) -> HTMLResponse:
        try:
            out = backend.decision_history(DecisionHistoryInput(decision_id=decision_id))
        except MemkeepToolError as exc:
            return page(request, "error.html", error=f"{exc.code}: {exc.message}")
        names = {r["repo_id"]: r["name"] for r in backend.repos()}
        return page(request, "decision.html", out=out, repo_name=names.get(out.repo_id, ""))

    @ui.get("/review", response_class=HTMLResponse)
    def review(request: Request, message: str | None = None) -> HTMLResponse:
        return page(
            request,
            "review.html",
            reviews=backend.list_reviews("open").reviews,
            error=None,
            message=message,
        )

    @ui.post("/review/{review_id}")
    async def review_post(request: Request, review_id: str) -> Response:
        data = await form(request)
        action = data.get("action", "")
        patch = ReviewPatch(title=data.get("title") or None) if action == "edit" else None
        try:
            out = backend.review_decision(
                ReviewDecisionInput(review_id=review_id, action=action, patch=patch)
            )
        except (MemkeepToolError, ValidationError) as exc:
            reason = exc.code if isinstance(exc, MemkeepToolError) else "INVALID_ARGUMENT"
            return page(
                request,
                "review.html",
                reviews=backend.list_reviews("open").reviews,
                error=reason,
                message=None,
            )
        return RedirectResponse(f"/review?message=revisão+{out.status}", status_code=303)

    @ui.get("/repos", response_class=HTMLResponse)
    def repos_page(request: Request) -> HTMLResponse:
        return page(
            request,
            "repos.html",
            repos=backend.repos(),
            provider=backend.svc.settings.llm.provider,
            error=None,
        )

    @ui.post("/repos")
    async def repos_post(request: Request) -> Response:
        data = await form(request)
        flags = {
            "open": {"is_confidential": False, "allow_cloud_llm": False},
            "cloud": {"is_confidential": False, "allow_cloud_llm": True},
            "local": {"allow_cloud_llm": False},
            "confidential": {"is_confidential": True, "allow_cloud_llm": False},
        }.get(data.get("mode", ""))
        try:
            if flags is None:
                raise MemkeepToolError("INVALID_ARGUMENT", "unknown mode")
            backend.update_repo(data.get("repo_id", ""), **flags)
        except MemkeepToolError as exc:
            return page(
                request,
                "repos.html",
                repos=backend.repos(),
                provider=backend.svc.settings.llm.provider,
                error=f"{exc.code}: {exc.message}",
            )
        return RedirectResponse("/repos", status_code=303)

    return ui
