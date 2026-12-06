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

from recordhub.external.api.dto import (
    BotSubmitReviewRequest,
    LogsQueryRequest,
    NotificationSendRequest,
    PersonCreateRequest,
    PersonUpdateRequest,
    ReviewsPendingRequest,
    SubmitWorkLogRequest,
    VerifyRequest,
)
from recordhub.external.api.ops_auth import OpsGuard
from recordhub.external.web.routes import create_web_router, mount_web_assets
from recordhub.internal.kernel import DomainError
from recordhub.internal.notification import DeliveryContext, DeliveryMode
from recordhub.internal.organization import Person
from recordhub.internal.organization.access import widest_scope
from recordhub.internal.web.signin import identify
from recordhub.internal.worklog.query import QueryWorkLogs
from recordhub.internal.worklog.review import PendingReviews, SubmitReview
from recordhub.internal.worklog.submission import (
    SUPPORTED_ROLES,
    SubmitWorkLog,
    submittable_departments,
)

# 业务码 → HTTP 状态码。未列出的非 OK 码一律 400。
BUSINESS_STATUS = {
    "NO_PERSON": 404,
    "PERSON_ID_UNKNOWN": 404,
    "ITEM_NOT_FOUND": 404,
    "TARGET_NOT_FOUND": 404,
    "IDENTITY_CONFLICT": 400,
    "OUT_OF_SCOPE": 403,
}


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
    # ops 闸门实例整个 app 共用：锁状态跟着它走，重启即清零。
    ops_guard = OpsGuard(settings.ops_token, settings.ops_password)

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

    def require_ops(
        authorization: Annotated[str | None, Header()] = None,
        x_ops_password: Annotated[str | None, Header()] = None,
    ) -> None:
        """ops 走双因子：Bearer 令牌 + X-Ops-Password 密码，缺一不可。"""
        ops_guard.check(authorization, x_ops_password)

    def identify_person(name: str, code: str) -> Person:
        """按姓名 + 手机号后四位认定一个人；认不准就说认不准。"""
        status, person = identify(application.organization, name, code)
        if status == "OK" and person is not None:
            return person
        if status == "NO_PERSON":
            raise HTTPException(status_code=404, detail="NO_PERSON")
        raise HTTPException(status_code=400, detail="IDENTITY_CONFLICT")

    def review_day(window: dict[str, object]) -> date | None:
        """审核当天是哪天：路由没有时钟，从审核窗口的截止时间上取。"""
        deadline = str((window or {}).get("deadline_at", ""))
        try:
            return date.fromisoformat(deadline[:10])
        except ValueError:
            return None

    def mark_submitted(
        person_id: str,
        items: list[dict[str, object]],
        window: dict[str, object],
    ) -> list[dict[str, object]]:
        """待审列表逐条标记是否已确认。

        生产环境走 direct_logs，待批列表里已经包含已确认的条目；这里按
        网页端同一份「当天已提交」记录打标，机器人据此显示「已确认」。
        """
        day = review_day(window)
        submitted = (
            application.reviews.submitted(person_id, "log", day)
            if day is not None and items
            else {}
        )
        return [
            {**item, "submitted": str(item.get("item_id", "")) in submitted}
            for item in items
        ]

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

    # ops 路由组：处理逻辑与 admin 一致，只是把闸门换成双因子。
    @app.post(
        "/api/v1/ops/worklogs/{target_date}/run",
        dependencies=[Depends(require_ops)],
    )
    def ops_run_worklog(target_date: date) -> dict[str, object]:
        return run_worklog(target_date)

    @app.post(
        "/api/v1/ops/worklogs/{target_date}/resume",
        dependencies=[Depends(require_ops)],
    )
    def ops_resume_worklog(target_date: date) -> dict[str, object]:
        return resume_worklog(target_date)

    @app.post(
        "/api/v1/ops/worklogs/{target_date}/statistics",
        dependencies=[Depends(require_ops)],
    )
    def ops_statistics(target_date: date) -> dict[str, object]:
        return statistics(target_date)

    @app.post(
        "/api/v1/ops/worklogs/{target_date}/reviews/merge",
        dependencies=[Depends(require_ops)],
    )
    def ops_merge_reviews(target_date: date) -> dict[str, object]:
        return merge_reviews(target_date)

    @app.post(
        "/api/v1/ops/worklogs/{target_date}/finalize",
        dependencies=[Depends(require_ops)],
    )
    def ops_finalize(target_date: date) -> dict[str, object]:
        return finalize(target_date)

    @app.post(
        "/api/v1/ops/worklogs/{target_date}/final-evaluations",
        dependencies=[Depends(require_ops)],
    )
    def ops_final_evaluations(target_date: date) -> dict[str, object]:
        return final_evaluations(target_date)

    @app.get(
        "/api/v1/ops/worklogs/{target_date}/issues",
        dependencies=[Depends(require_ops)],
    )
    def ops_issues(target_date: date) -> dict[str, object]:
        return issues(target_date)

    @app.post("/api/v1/ops/notifications/send", dependencies=[Depends(require_ops)])
    def ops_send_notifications(request: NotificationSendRequest) -> dict[str, object]:
        return send_notifications(request)

    @app.get(
        "/api/v1/ops/notifications/{target_date}",
        dependencies=[Depends(require_ops)],
    )
    def ops_notification_status(target_date: date) -> dict[str, object]:
        return notification_status(target_date)

    @app.post(
        "/api/v1/ops/organization/refresh",
        dependencies=[Depends(require_ops)],
    )
    def ops_refresh_organization() -> dict[str, object]:
        return refresh_organization()

    @app.get(
        "/api/v1/ops/organization/persons",
        dependencies=[Depends(require_ops)],
    )
    def ops_list_persons() -> dict[str, object]:
        return list_persons()

    @app.post(
        "/api/v1/ops/organization/persons",
        dependencies=[Depends(require_ops)],
    )
    def ops_add_person(request: PersonCreateRequest) -> dict[str, object]:
        return add_person(request)

    @app.put(
        "/api/v1/ops/organization/persons/{person_id}",
        dependencies=[Depends(require_ops)],
    )
    def ops_update_person(person_id: str, request: PersonUpdateRequest) -> dict[str, object]:
        return update_person(person_id, request)

    @app.delete(
        "/api/v1/ops/organization/persons/{person_id}",
        dependencies=[Depends(require_ops)],
    )
    def ops_delete_person(person_id: str) -> dict[str, object]:
        return delete_person(person_id)

    @app.post(
        "/api/v1/ops/analysis/{kind}/{scheduled_date}",
        dependencies=[Depends(require_ops)],
    )
    def ops_run_analysis(kind: str, scheduled_date: date) -> dict[str, object]:
        return run_analysis(kind, scheduled_date)

    @app.post(
        "/api/v1/ops/analysis/runs/{run_id}/resume",
        dependencies=[Depends(require_ops)],
    )
    def ops_resume_analysis(run_id: str) -> dict[str, object]:
        return resume_analysis(run_id)

    @app.get(
        "/api/v1/ops/analysis/runs/{run_id}",
        dependencies=[Depends(require_ops)],
    )
    def ops_get_analysis(run_id: str) -> dict[str, object]:
        return get_analysis(run_id)

    @app.post("/api/v1/ops/analysis/retry", dependencies=[Depends(require_ops)])
    def ops_retry_analysis(kind: str = "all") -> dict[str, object]:
        return retry_analysis(kind)

    @app.post("/api/v1/workbuddy/verify", dependencies=[Depends(require_workbuddy)])
    def verify(request: VerifyRequest) -> dict[str, object]:
        person = identify_person(request.name, request.code)
        organization = application.organization.get()
        departments = organization.department_map()
        submittable = submittable_departments(person, organization)
        roles = {
            membership.department_id: membership.role
            for membership in person.membership_list()
            if membership.role in SUPPORTED_ROLES
        }
        # 待审快照只加载一次：能不能审，从这一份快照里看。
        pending = application.reviews.pending(
            PendingReviews(person_id=person.person_id, kind="log", include_closed=True)
        )
        window = pending.get("window") or application.reviews.window()
        items = mark_submitted(
            person.person_id,
            list(pending.get("items") or []),
            window,
        )
        return {
            "person_id": person.person_id,
            "name": person.name,
            "can_submit": bool(submittable),
            "submittable_departments": [
                {
                    "department_id": department_id,
                    "department_name": (
                        departments[department_id].name
                        if department_id in departments
                        else ""
                    ),
                    "role": roles.get(department_id, ""),
                }
                for department_id in submittable
            ],
            # 已确认的条目不算待办：没有未确认的条目就不能再审。
            "can_review": any(not item["submitted"] for item in items),
            "can_query": True,
            "query_scope": widest_scope(person),
            "submit_window": application.submissions.submit_window(),
            "review_window": application.reviews.window(),
        }

    @app.post(
        "/api/v1/workbuddy/work-logs",
        dependencies=[Depends(require_workbuddy)],
    )
    def worklog_submit(request: SubmitWorkLogRequest) -> dict[str, object]:
        person = identify_person(request.name, request.code)
        return _business_result(
            application.submissions.submit(
                SubmitWorkLog(
                    person_id=person.person_id,
                    department_ids=request.department_ids,
                    progress=request.progress,
                    difficulties=request.difficulties,
                    reflection=request.reflection,
                    other=request.other,
                )
            )
        )

    @app.post(
        "/api/v1/workbuddy/reviews/pending",
        dependencies=[Depends(require_workbuddy)],
    )
    def pending_reviews(request: ReviewsPendingRequest) -> dict[str, object]:
        person = identify_person(request.name, request.code)
        result = application.reviews.pending(
            PendingReviews(
                person_id=person.person_id,
                kind="log",
                include_closed=True,
                page_size=10_000,
            )
        )
        payload = _query_result(result)
        window = payload.get("window", {})
        return {
            "window": window,
            "deadlines": payload.get("deadlines", []),
            "items": mark_submitted(
                person.person_id,
                list(payload.get("items") or []),
                window,
            ),
        }

    @app.post("/api/v1/workbuddy/reviews", dependencies=[Depends(require_workbuddy)])
    def submit_review(request: BotSubmitReviewRequest) -> dict[str, object]:
        person = identify_person(request.name, request.code)
        return _business_result(
            application.reviews.submit(
                SubmitReview(
                    person_id=person.person_id,
                    item_id=request.item_id,
                    decision=request.decision,
                    edited=request.edited,
                )
            )
        )

    @app.post("/api/v1/workbuddy/logs", dependencies=[Depends(require_workbuddy)])
    def logs(request: LogsQueryRequest) -> dict[str, object]:
        person = identify_person(request.name, request.code)
        payload = _query_result(
            application.queries.query(
                QueryWorkLogs(
                    person_id=person.person_id,
                    target=request.target,
                    range=request.range,
                    offset=request.offset,
                )
            )
        )
        return {
            "range": payload.get("range", {}),
            "summary": payload.get("summary", {}),
            "roster": payload.get("roster", []),
            "items": payload.get("items", []),
            "next_offset": payload.get("next_offset"),
        }

    return app


def _business_result(result) -> dict[str, object]:
    payload = result.model_dump(mode="json") if hasattr(result, "model_dump") else dict(result)
    _raise_for_code(payload.get("code"))
    return payload


def _query_result(result: dict[str, object]) -> dict[str, object]:
    payload = dict(result)
    _raise_for_code(payload.get("code"))
    return payload


def _raise_for_code(code: object) -> None:
    if code in {None, "OK"}:
        return
    text = str(code)
    raise HTTPException(status_code=BUSINESS_STATUS.get(text, 400), detail=text)
