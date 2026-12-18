"""Management Web UI routes: scheduled tasks, decision history, review queue, and repos."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from memkeep.agent_catalog import AGENT_NAMES, EFFORTS, PERMISSION_ARGS, PERMISSIONS, agent_models
from memkeep.agent_commands import find_agent_executable
from memkeep.models.decisions_api import (
    DecisionHistoryInput,
    ListDecisionsInput,
    ReviewDecisionInput,
    ReviewPatch,
)
from memkeep.models.tools import MemkeepToolError
from memkeep.scheduler import ScheduleRequest

SCHEDULE_PROJECT = "COALESCE('repo:' || s.repo_id, 'path:' || NULLIF(s.cwd, ''), 'unknown')"
SCHEDULE_SESSIONS = """
    FROM sessions s LEFT JOIN repos r ON r.repo_id = s.repo_id
    WHERE s.tombstoned = 0 AND s.is_sidechain = 0 AND s.parent_session_id IS NULL
    AND s.format_version != 'placeholder' AND s.agent IN ('codex','claude_code','antigravity')
"""

PageRenderer = Callable[..., HTMLResponse]


async def _parse_form(request: Request) -> dict[str, str]:
    raw = (await request.body()).decode("utf-8", errors="replace")
    return {k: v[-1] for k, v in parse_qs(raw, keep_blank_values=True).items()}


def _load_schedule_projects(backend: Any) -> dict[str, dict[str, Any]]:
    projects: dict[str, dict[str, Any]] = {}
    for row in backend.svc.db.query(
        f"SELECT {SCHEDULE_PROJECT} AS project, r.name, s.cwd, s.agent, COUNT(*) AS total "
        f"{SCHEDULE_SESSIONS} GROUP BY project, s.agent ORDER BY r.name COLLATE NOCASE, project"
    ):
        name = row["name"] or (Path(row["cwd"]).name if row["cwd"] else "No project")
        project = projects.setdefault(row["project"], {"name": name, "agents": {}})
        project["agents"][row["agent"]] = row["total"]
    for repo in backend.svc.db.query("SELECT repo_id, name, root_path FROM repos ORDER BY name"):
        key = "repo:" + repo["repo_id"]
        project = projects.setdefault(key, {"name": repo["name"], "agents": {}})
        project["can_create"] = bool(repo["root_path"] and Path(repo["root_path"]).is_dir())
    return projects


def _group_tasks(backend: Any, tasks: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    if not tasks:
        return groups
    ids = [task["session_id"] for task in tasks]
    names = dict(
        backend.svc.db.query(
            "SELECT s.session_id, r.name "
            "FROM sessions s JOIN repos r ON r.repo_id = s.repo_id "
            "WHERE s.session_id IN (SELECT value FROM json_each(?))",
            (json.dumps(ids),),
        )
    )
    for task in tasks:
        name = names.get(task["session_id"]) or Path(task["cwd"]).name
        groups.setdefault(name or "No project", []).append(task)
    return groups


def _render_schedule_page(
    backend: Any,
    render: PageRenderer,
    request: Request,
    error: str | None = None,
    draft: dict[str, str] | None = None,
) -> HTMLResponse:
    scheduler = backend.svc.extra.get("scheduler")
    tasks = scheduler.list() if scheduler else []
    offline = backend.svc.settings.privacy.offline
    response = render(
        request,
        "schedule.html",
        task_groups=_group_tasks(backend, tasks),
        projects=_load_schedule_projects(backend),
        agents=AGENT_NAMES,
        availability={agent: bool(find_agent_executable(agent)) for agent in AGENT_NAMES},
        efforts=EFFORTS,
        draft=draft or {},
        error=error,
        available=bool(scheduler) and not offline,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


def register_schedule_routes(ui: APIRouter, backend: Any, render: PageRenderer) -> None:
    @ui.get("/schedule/conversations")
    def schedule_conversations(project: str, agent: str) -> JSONResponse:
        sessions = backend.svc.db.query(
            "SELECT s.session_id, s.title, s.started_at, s.git_branch "
            f"{SCHEDULE_SESSIONS} AND {SCHEDULE_PROJECT} = ? AND s.agent = ? "
            "ORDER BY s.started_at DESC",
            (project, agent),
        )
        return JSONResponse([dict(row) for row in sessions], headers={"Cache-Control": "no-store"})

    @ui.get("/schedule/options/{agent}")
    def schedule_options(agent: str) -> JSONResponse:
        if agent not in AGENT_NAMES:
            return JSONResponse({"error": "Unknown agent."}, status_code=404)
        executable = find_agent_executable(agent)
        models = (
            agent_models(agent) if executable and not backend.svc.settings.privacy.offline else []
        )
        perms = [
            {"value": mode, "label": PERMISSIONS[mode][0], "description": PERMISSIONS[mode][1]}
            for mode in ("default", *PERMISSION_ARGS[agent])
        ]
        return JSONResponse(
            {"models": models, "permissions": perms}, headers={"Cache-Control": "no-store"}
        )

    @ui.get("/schedule", response_class=HTMLResponse)
    def schedule(request: Request) -> HTMLResponse:
        return _render_schedule_page(backend, render, request)

    @ui.post("/schedule")
    async def schedule_create(request: Request) -> Response:
        data = await _parse_form(request)
        scheduler = backend.svc.extra.get("scheduler")
        if not scheduler:
            return _render_schedule_page(
                backend, render, request, "Scheduler is not active on this service."
            )
        try:
            req = ScheduleRequest(
                session_id=data.get("session_id", ""),
                prompt=data.get("prompt", ""),
                model=data.get("model", ""),
                effort=data.get("effort", ""),
                when=data.get("run_at", ""),
                permission=data.get("permission", "default"),
                project=data.get("project", ""),
                selected_agent=data.get("agent", ""),
            )
            await run_in_threadpool(scheduler.create, req)
        except ValueError as exc:
            return await run_in_threadpool(
                _render_schedule_page, backend, render, request, str(exc), data
            )
        return RedirectResponse("/schedule", status_code=303)

    @ui.post("/schedule/{task_id}/cancel")
    def schedule_cancel(task_id: str) -> Response:
        scheduler = backend.svc.extra.get("scheduler")
        if scheduler:
            scheduler.cancel(task_id)
        return RedirectResponse("/schedule", status_code=303)


def _register_decision_pages(ui: APIRouter, backend: Any, render: PageRenderer) -> None:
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
                safe_status = status if status in ("all", "active", "superseded") else "all"
                out = backend.list_decisions(
                    ListDecisionsInput(
                        repo=repo,
                        branch=branch or None,
                        topic=topic or None,
                        status=safe_status,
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
        return render(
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
            return render(request, "error.html", error=f"{exc.code}: {exc.message}")
        names = {r["repo_id"]: r["name"] for r in backend.repos()}
        return render(request, "decision.html", out=out, repo_name=names.get(out.repo_id, ""))


def _register_review_and_repo_pages(ui: APIRouter, backend: Any, render: PageRenderer) -> None:
    @ui.get("/review", response_class=HTMLResponse)
    def review(request: Request, message: str | None = None) -> HTMLResponse:
        return render(
            request,
            "review.html",
            reviews=backend.list_reviews("open").reviews,
            error=None,
            message=message,
        )

    @ui.post("/review/{review_id}")
    async def review_post(request: Request, review_id: str) -> Response:
        data = await _parse_form(request)
        action = data.get("action", "")
        patch = ReviewPatch(title=data.get("title") or None) if action == "edit" else None
        try:
            out = backend.review_decision(
                ReviewDecisionInput(review_id=review_id, action=action, patch=patch)
            )
        except (MemkeepToolError, ValidationError) as exc:
            reason = exc.code if isinstance(exc, MemkeepToolError) else "INVALID_ARGUMENT"
            return render(
                request,
                "review.html",
                reviews=backend.list_reviews("open").reviews,
                error=reason,
                message=None,
            )
        return RedirectResponse(f"/review?message=review+{out.status}", status_code=303)

    @ui.get("/repos", response_class=HTMLResponse)
    def repos_page(request: Request) -> HTMLResponse:
        return render(
            request,
            "repos.html",
            repos=backend.repos(),
            provider=backend.svc.settings.llm.provider,
            error=None,
        )

    @ui.post("/repos")
    async def repos_post(request: Request) -> Response:
        data = await _parse_form(request)
        flags = {
            "open": {"is_confidential": False, "allow_cloud_llm": False},
            "cloud": {"is_confidential": False, "allow_cloud_llm": True},
            "local": {"allow_cloud_llm": False},
            "confidential": {"is_confidential": True, "allow_cloud_llm": False},
        }.get(data.get("mode", ""))
        if flags is None:
            return render(
                request,
                "repos.html",
                repos=backend.repos(),
                provider=backend.svc.settings.llm.provider,
                error="INVALID_ARGUMENT: unknown mode",
            )
        try:
            backend.update_repo(data.get("repo_id", ""), **flags)
        except MemkeepToolError as exc:
            return render(
                request,
                "repos.html",
                repos=backend.repos(),
                provider=backend.svc.settings.llm.provider,
                error=f"{exc.code}: {exc.message}",
            )
        return RedirectResponse("/repos", status_code=303)


def register_governance_routes(ui: APIRouter, backend: Any, render: PageRenderer) -> None:
    _register_decision_pages(ui, backend, render)
    _register_review_and_repo_pages(ui, backend, render)
