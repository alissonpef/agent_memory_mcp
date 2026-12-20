"""REST API ``/api/*`` (PRD 5.8). Same contracts as the MCP tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ValidationError

from memkeep import __version__
from memkeep.metrics import (
    INGEST_LINES,
    METRICS,
    PARSE_ERRORS,
    REDACTIONS,
    SEARCH_LATENCY,
)
from memkeep.models.decisions_api import (
    ConsolidateOutput,
    DecisionHistoryInput,
    DecisionHistoryOutput,
    ListDecisionsInput,
    ListDecisionsOutput,
    ListReviewsOutput,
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

ERROR_STATUS = {
    "REPO_NOT_FOUND": 404,
    "SESSION_NOT_FOUND": 404,
    "DECISION_NOT_FOUND": 404,
    "REPO_AMBIGUOUS": 409,
    "INVALID_ARGUMENT": 400,
    "DAEMON_UNAVAILABLE": 503,
    "CLOUD_LLM_BLOCKED": 403,
    "INTERNAL": 500,
}
LIST_PARAMS = {"agents", "kinds", "from_agents", "supersedes"}


class RescanRequest(BaseModel):
    agent: str | None = None
    full: bool = False


def error_response(exc: MemkeepToolError) -> JSONResponse:
    return JSONResponse(exc.payload().model_dump(), status_code=ERROR_STATUS.get(exc.code, 500))


def _query_model[M: BaseModel](model: type[M], request: Request) -> M:
    """Build a contract model from query params (repeated keys become lists)."""
    data: dict[str, Any] = {}
    for key in request.query_params:
        values = request.query_params.getlist(key)
        if key in LIST_PARAMS:
            data[key] = [v for v in values if v]
        else:
            data[key] = values[-1] or None  # "" = null (query strings have no null)
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        msg = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5])
        raise MemkeepToolError("INVALID_ARGUMENT", msg) from None


def _register_core_routes(api: APIRouter, backend: Any) -> None:
    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @api.get("/metrics")
    def metrics() -> PlainTextResponse:
        METRICS.ensure(
            counters=(INGEST_LINES, REDACTIONS, PARSE_ERRORS), histograms=(SEARCH_LATENCY,)
        )
        return PlainTextResponse(METRICS.render(), media_type="text/plain; version=0.0.4")

    @api.get("/status", response_model=MemoryStatus)
    def status() -> MemoryStatus:
        return backend.status()  # type: ignore[no-any-return]

    @api.get("/usage")
    def usage(
        granularity: Literal["hour", "day", "week", "month"] = "day",
        repo_id: str | None = None,
        agent: str | None = None,
        model: str | None = None,
        include_sidechains: bool = True,
    ) -> dict[str, Any]:
        return backend.token_usage(  # type: ignore[no-any-return]
            granularity=granularity,
            repo_id=repo_id or None,
            agent=agent or None,
            model=model or None,
            include_sidechains=include_sidechains,
        )

    @api.get("/search", response_model=SearchResponse)
    def search(request: Request) -> SearchResponse:
        return backend.search(_query_model(SearchMemoryInput, request))  # type: ignore[no-any-return]

    @api.get("/handoff", response_model=Handoff)
    def handoff(request: Request) -> Handoff:
        return backend.handoff(_query_model(HandoffInput, request))  # type: ignore[no-any-return]

    @api.get("/repos")
    def repos() -> list[dict[str, Any]]:
        return backend.repos()  # type: ignore[no-any-return]

    @api.patch("/repos/{repo_id:path}")
    def patch_repo(repo_id: str, body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        flags = {
            k: body[k]
            for k in ("is_confidential", "allow_cloud_llm")
            if isinstance(body.get(k), bool)
        }
        return backend.update_repo(repo_id, **flags)  # type: ignore[no-any-return]


def _register_session_routes(api: APIRouter, backend: Any) -> None:
    @api.get("/sessions", response_model=ListSessionsOutput)
    def sessions(request: Request) -> ListSessionsOutput:
        return backend.list_sessions(_query_model(ListSessionsInput, request))  # type: ignore[no-any-return]

    @api.get("/sessions/{session_id}", response_model=SessionContextOutput)
    def session(
        session_id: str,
        around_message_id: str | None = None,
        window: Annotated[int, Query(ge=1, le=40)] = 10,
        include_discarded: bool = False,
    ) -> SessionContextOutput:
        req = SessionContextInput(
            session_id=session_id,
            around_message_id=around_message_id,
            window=window,
            include_discarded=include_discarded,
        )
        return backend.session_context(req)  # type: ignore[no-any-return]

    @api.delete("/sessions/{session_id}")
    def forget_session(session_id: str) -> dict[str, int]:
        return backend.forget(session_id=session_id)  # type: ignore[no-any-return]


def _register_decision_routes(api: APIRouter, backend: Any) -> None:
    @api.get("/decisions", response_model=ListDecisionsOutput)
    def decisions(request: Request) -> ListDecisionsOutput:
        return backend.list_decisions(_query_model(ListDecisionsInput, request))  # type: ignore[no-any-return]

    @api.get("/decisions/{decision_id}/history", response_model=DecisionHistoryOutput)
    def decision_history(decision_id: str) -> DecisionHistoryOutput:
        return backend.decision_history(DecisionHistoryInput(decision_id=decision_id))  # type: ignore[no-any-return]

    @api.get("/decisions/topic/{topic}/history", response_model=DecisionHistoryOutput)
    def topic_history(topic: str, request: Request) -> DecisionHistoryOutput:
        params = {k: request.query_params[k] for k in ("repo", "cwd") if k in request.query_params}
        return backend.decision_history(DecisionHistoryInput(topic=topic, **params))  # type: ignore[no-any-return]

    @api.post("/consolidate", response_model=ConsolidateOutput, status_code=202)
    def consolidate(body: Annotated[dict[str, Any], Body()]) -> ConsolidateOutput:
        limit = body.get("limit")
        return backend.consolidate_async(  # type: ignore[no-any-return]
            body.get("repo"), body.get("session_id"), int(limit) if limit else None
        )


def _register_review_and_ingest_routes(
    api: APIRouter, backend: Any, rescan: Callable[[str | None, bool], str] | None
) -> None:

    @api.get("/review", response_model=ListReviewsOutput)
    def reviews(status: str = "open") -> ListReviewsOutput:
        return backend.list_reviews(status)  # type: ignore[no-any-return]

    @api.post("/review/{review_id}", response_model=ReviewDecisionOutput)
    def review(review_id: str, body: Annotated[dict[str, Any], Body()]) -> ReviewDecisionOutput:
        try:
            inp = ReviewDecisionInput.model_validate({**body, "review_id": review_id})
        except ValidationError as exc:
            raise MemkeepToolError(
                "INVALID_ARGUMENT",
                "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:5]),
            ) from None
        return backend.review_decision(inp)  # type: ignore[no-any-return]

    @api.post("/memories", response_model=RememberOutput)
    def memories(inp: Annotated[RememberInput, Body()]) -> RememberOutput:
        return backend.remember(inp)  # type: ignore[no-any-return]

    @api.post("/ingest/rescan", status_code=202)
    def ingest_rescan(req: Annotated[RescanRequest | None, Body()] = None) -> dict[str, str]:
        if rescan is None:
            raise MemkeepToolError("DAEMON_UNAVAILABLE", "this server does not run the ingester")
        req = req or RescanRequest()
        return {"job_id": rescan(req.agent, req.full)}


def build_api_router(
    backend: Any, *, rescan: Callable[[str | None, bool], str] | None = None
) -> APIRouter:
    api = APIRouter(prefix="/api")
    _register_core_routes(api, backend)
    _register_session_routes(api, backend)
    _register_decision_routes(api, backend)
    _register_review_and_ingest_routes(api, backend, rescan)
    return api
