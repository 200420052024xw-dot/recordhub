from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from datetime import date
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from recordhub.external.api.cursor import CursorError, decode_cursor, encode_cursor
from recordhub.external.api.dto import (
    IdentityRequest,
    NotificationSendRequest,
    PendingReviewRequest,
    PersonCreateRequest,
    PersonUpdateRequest,
    PreviousEvaluationRequest,
    QueryRequest,
    SubmitReviewRequest,
    SubmitWorkLogRequest,
)
from recordhub.external.web.routes import create_web_router, mount_web_assets
from recordhub.internal.kernel import DomainError
from recordhub.internal.notification import DeliveryContext, DeliveryMode
from recordhub.internal.worklog.query import QueryWorkLogs
from recordhub.internal.worklog.review import PendingReviews, SubmitReview


def _error(
    status: int,
    code: str,
    message: str,
    request_id: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
                "request_id": request_id,
            }
        },
    )


def _require_token(expected: str, authorization: str | None) -> None:
    if not expected:
        raise HTTPException(status_code=503, detail="Endpoint token is not configured")
    supplied = (
        authorization[len("Bearer ") :]
        if authorization and authorization.startswith("Bearer ")
        else ""
    )
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Invalid bearer token")


def create_app(application: Any) -> FastAPI:
    settings = application.settings

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        application.start_background()
        try:
            yield
        finally:
            application.stop_background()

    app = FastAPI(title="RecordHub", version="2.0.0", lifespan=lifespan)
    app.include_router(create_web_router(application))
    mount_web_assets(app)

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        request.state.request_id = request.headers.get("X-Request-ID") or str(uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        status = {
            "not_found": 404,
            "conflict": 409,
            "unavailable": 503,
        }.get(exc.code, 400)
        return _error(
            status,
            exc.code,
            exc.message,
            request.state.request_id,
            exc.details,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return _error(
            exc.status_code,
            "http_error",
            str(exc.detail),
            request.state.request_id,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return _error(
            422,
            "validation_error",
            "请求参数校验失败",
            request.state.request_id,
            {"errors": jsonable_encoder(exc.errors())},
        )

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        return _error(
            500,
            "internal_error",
            str(exc),
            request.state.request_id,
        )

    def require_admin(authorization: Annotated[str | None, Header()] = None) -> None:
        _require_token(settings.admin_token, authorization)

    def require_workbuddy(authorization: Annotated[str | None, Header()] = None) -> None:
        _require_token(settings.workbuddy_token, authorization)

    def require_query(authorization: Annotated[str | None, Header()] = None) -> None:
        _require_token(settings.query_token, authorization)

    def require_review(authorization: Annotated[str | None, Header()] = None) -> None:
        _require_token(settings.review_token, authorization)

    @app.get("/api/v1/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/health/ready")
    def ready() -> dict[str, str]:
        return {"status": "ready"}

    @app.post(
        "/api/v1/admin/worklogs/{target_date}/run",
        dependencies=[Depends(require_admin)],
    )
    def run_worklog(target_date: date) -> dict[str, object]:
        return application.worklogs.start(target_date).model_dump(mode="json")

    @app.post(
        "/api/v1/admin/worklogs/{target_date}/resume",
        dependencies=[Depends(require_admin)],
    )
    def resume_worklog(target_date: date) -> dict[str, object]:
        return application.worklogs.resume(target_date).model_dump(mode="json")

    @app.post(
        "/api/v1/admin/worklogs/{target_date}/statistics",
        dependencies=[Depends(require_admin)],
    )
    def statistics(target_date: date) -> dict[str, object]:
        return application.worklogs.refresh_submission_statistics(target_date)

    @app.post(
        "/api/v1/admin/worklogs/{target_date}/reviews/merge",
        dependencies=[Depends(require_admin)],
    )
    def merge_reviews(target_date: date) -> dict[str, object]:
        return application.reviews.merge(target_date)

    @app.post(
        "/api/v1/admin/worklogs/{target_date}/finalize",
        dependencies=[Depends(require_admin)],
    )
    def finalize(target_date: date) -> dict[str, object]:
        return application.worklogs.finalize_pending_confirmations(target_date)

    @app.post(
        "/api/v1/admin/worklogs/{target_date}/final-evaluations",
        dependencies=[Depends(require_admin)],
    )
    def final_evaluations(target_date: date) -> dict[str, object]:
        return application.worklogs.write_final_evaluations(target_date)

    @app.get(
        "/api/v1/admin/worklogs/{target_date}/issues",
        dependencies=[Depends(require_admin)],
    )
    def issues(target_date: date) -> dict[str, object]:
        snapshot = application.state.load_snapshot(target_date)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"{target_date} 没有当日快照")
        return {"target_date": target_date.isoformat(), "issues": snapshot.issues}

    @app.post("/api/v1/admin/notifications/send", dependencies=[Depends(require_admin)])
    def send_notifications(request: NotificationSendRequest) -> dict[str, object]:
        results = []
        for target_date in dict.fromkeys(request.dates):
            context = DeliveryContext(
                mode=DeliveryMode.MANUAL,
                target_date=target_date,
                confirm_unsent=request.confirm_unsent,
            )
            if request.workflow in {"all", "worklog"}:
                results.append(
                    application.worklogs.send_notifications(
                        target_date,
                        request.message_type,
                        context=context,
                    )
                )
            if request.workflow in {"all", "periodic_analysis"}:
                results.append(
                    application.periodic.send_notifications(
                        target_date,
                        request.message_type,
                        request.kind,
                        context=context,
                    )
                )
        return {"results": results}

    @app.get(
        "/api/v1/admin/notifications/{target_date}",
        dependencies=[Depends(require_admin)],
    )
    def notification_status(target_date: date) -> dict[str, object]:
        sender = application.worklogs.notifications
        return {
            "target_date": target_date.isoformat(),
            "messages": sender.for_date(target_date),
        }

    @app.post(
        "/api/v1/admin/organization/refresh",
        dependencies=[Depends(require_admin)],
    )
    def refresh_organization() -> dict[str, object]:
        organization = application.organization.refresh()
        return {
            "persons": len(organization.persons),
            "departments": len(organization.departments),
            "anomalies": organization.anomalies,
        }

    @app.get(
        "/api/v1/admin/organization/persons",
        dependencies=[Depends(require_admin)],
    )
    def list_persons() -> dict[str, object]:
        organization = application.organization.get()
        return {
            "persons": [person.model_dump(mode="json") for person in organization.persons]
        }

    @app.post(
        "/api/v1/admin/organization/persons",
        dependencies=[Depends(require_admin)],
    )
    def add_person(request: PersonCreateRequest) -> dict[str, object]:
        organization = application.organization.add_person(request.to_person())
        return {"persons": len(organization.persons)}

    @app.put(
        "/api/v1/admin/organization/persons/{person_id}",
        dependencies=[Depends(require_admin)],
    )
    def update_person(person_id: str, request: PersonUpdateRequest) -> dict[str, object]:
        organization = application.organization.update_person(person_id, request.changes())
        return {"persons": len(organization.persons)}

    @app.delete(
        "/api/v1/admin/organization/persons/{person_id}",
        dependencies=[Depends(require_admin)],
    )
    def delete_person(person_id: str) -> dict[str, object]:
        organization = application.organization.remove_person(person_id)
        return {"persons": len(organization.persons)}

    @app.post(
        "/api/v1/admin/analysis/{kind}/{scheduled_date}",
        dependencies=[Depends(require_admin)],
    )
    def run_analysis(kind: str, scheduled_date: date) -> dict[str, object]:
        return application.periodic.start(kind, scheduled_date).model_dump(mode="json")

    @app.post(
        "/api/v1/admin/analysis/runs/{run_id}/resume",
        dependencies=[Depends(require_admin)],
    )
    def resume_analysis(run_id: str) -> dict[str, object]:
        return application.periodic.resume(run_id).model_dump(mode="json")

    @app.get(
        "/api/v1/admin/analysis/runs/{run_id}",
        dependencies=[Depends(require_admin)],
    )
    def get_analysis(run_id: str) -> dict[str, object]:
        run = application.periodic.state.load(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="周期分析任务不存在")
        return run.model_dump(mode="json")

    @app.post("/api/v1/admin/analysis/retry", dependencies=[Depends(require_admin)])
    def retry_analysis(kind: str = "all") -> dict[str, object]:
        runs = application.periodic.retry_blocked(kind)
        return {"runs": [run.model_dump(mode="json") for run in runs]}

    @app.post(
        "/api/v1/workbuddy/work-logs/identity",
        dependencies=[Depends(require_workbuddy)],
    )
    def worklog_identity(request: IdentityRequest) -> dict[str, object]:
        return _business_result(application.submissions.resolve(request.name))

    @app.post(
        "/api/v1/workbuddy/work-logs",
        dependencies=[Depends(require_workbuddy)],
    )
    def worklog_submit(request: SubmitWorkLogRequest) -> dict[str, object]:
        return _business_result(application.submissions.submit(request))

    @app.post(
        "/api/v1/workbuddy/work-logs/automation-created",
        dependencies=[Depends(require_workbuddy)],
    )
    def automation_created(request: PreviousEvaluationRequest) -> dict[str, object]:
        return _business_result(
            application.submissions.acknowledge_automation(request.person_id)
        )

    @app.post(
        "/api/v1/workbuddy/work-logs/previous-evaluation",
        dependencies=[Depends(require_query)],
    )
    def previous_evaluation(request: PreviousEvaluationRequest) -> dict[str, object]:
        return _business_result(application.queries.previous_evaluation(request.person_id))

    @app.post(
        "/api/v1/workbuddy/queries/identity",
        dependencies=[Depends(require_query)],
    )
    def query_identity(request: IdentityRequest) -> dict[str, object]:
        return _business_result(application.queries.identity(request.name))

    @app.post("/api/v1/workbuddy/queries", dependencies=[Depends(require_query)])
    def query(request: QueryRequest) -> dict[str, object]:
        offset = _offset(request.cursor, settings.query_token)
        result = application.queries.query(
            QueryWorkLogs(
                person_id=request.person_id,
                mode=request.mode,
                target=request.target,
                range=request.range,
                content=request.content,
                offset=offset,
            )
        )
        return _query_result(result, settings.query_token)

    @app.post(
        "/api/v1/workbuddy/reviews/pending",
        dependencies=[Depends(require_review)],
    )
    def pending_reviews(request: PendingReviewRequest) -> dict[str, object]:
        result = application.reviews.pending(
            PendingReviews(
                person_id=request.person_id,
                kind=request.kind,
                offset=_offset(request.cursor, settings.review_token),
            )
        )
        return _query_result(result, settings.review_token)

    @app.post("/api/v1/workbuddy/reviews", dependencies=[Depends(require_review)])
    def submit_review(request: SubmitReviewRequest) -> dict[str, object]:
        return _business_result(
            application.reviews.submit(
                SubmitReview(
                    person_id=request.person_id,
                    item_id=request.item_id,
                    decision=request.decision,
                    edited=request.edited,
                )
            )
        )

    return app


def _business_result(result) -> dict[str, object]:
    payload = result.model_dump(mode="json") if hasattr(result, "model_dump") else dict(result)
    if payload.get("code") not in {None, "OK"}:
        code = str(payload["code"])
        status = 404 if code in {"NO_PERSON", "PERSON_ID_UNKNOWN", "ITEM_NOT_FOUND"} else 400
        raise HTTPException(status_code=status, detail=code)
    return payload


def _query_result(result: dict[str, object], secret: str) -> dict[str, object]:
    payload = dict(result)
    if payload.get("code") not in {None, "OK"}:
        code = str(payload["code"])
        status = 404 if code in {"NO_PERSON", "TARGET_NOT_FOUND"} else 400
        raise HTTPException(status_code=status, detail=code)
    next_offset = payload.pop("next_offset", None)
    payload["next_cursor"] = (
        encode_cursor(next_offset, secret)
        if isinstance(next_offset, int) and next_offset
        else None
    )
    return payload


def _offset(cursor: str | None, secret: str) -> int:
    if not cursor:
        return 0
    try:
        return decode_cursor(cursor, secret)
    except CursorError as exc:
        raise HTTPException(status_code=400, detail="invalid_cursor") from exc
