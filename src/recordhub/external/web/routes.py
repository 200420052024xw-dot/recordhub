"""面向浏览器的端点：登录会话、今日待办、提交日志、提交审核。

登录者的 person_id 一律取自签名 cookie，不接受请求体或查询参数。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from recordhub.external.web.session import (
    COOKIE_NAME,
    DEFAULT_TTL_SECONDS,
    SessionError,
    issue,
    verify,
)
from recordhub.internal.kernel import StrictModel
from recordhub.internal.worklog.review import EditedReview, ReviewSection, SubmitReview
from recordhub.internal.worklog.submission import SubmitWorkLog

# 业务码 → HTTP 状态码。未列出的非 OK 码一律 400。
SUBMIT_LOG_STATUS = {
    "NO_PERSON": 404,
    "PERSON_ID_UNKNOWN": 404,
    "ROLE_NOT_SUPPORTED": 403,
    "DEPARTMENT_UNKNOWN": 400,
    "EMPTY_CONTENT": 400,
    "CLOSED": 409,
}
SUBMIT_REVIEW_STATUS = {
    "NOT_YOURS": 403,
    "ITEM_NOT_FOUND": 404,
    "EMPTY_EDITED": 400,
    "CLOSED": 409,
}
STATIC_DIR = Path(__file__).resolve().parent / "static"


class SignInRequest(StrictModel):
    name: str = Field(min_length=1, max_length=32)
    code: str = Field(min_length=4, max_length=4, pattern=r"^\d{4}$")


class WorkLogRequest(StrictModel):
    department_ids: list[str] | None = None
    progress: str = ""
    difficulties: str = ""
    reflection: str = ""
    other: str = ""


class ReviewSectionRequest(StrictModel):
    label: str = Field(min_length=1, max_length=64)
    text: str = ""


class ReviewRequest(StrictModel):
    item_id: str = Field(min_length=1, max_length=128)
    decision: Literal["accept", "edit"]
    positive: str | None = None
    improvement: str | None = None
    sections: list[ReviewSectionRequest] | None = None

    def edited(self) -> EditedReview | None:
        if self.decision == "accept":
            return None
        return EditedReview(
            positive=self.positive,
            improvement=self.improvement,
            sections=(
                [
                    ReviewSection(label=item.label, text=item.text)
                    for item in self.sections
                ]
                if self.sections is not None
                else None
            ),
        )


def create_web_router(application: Any) -> APIRouter:
    router = APIRouter(prefix="/api/v1/web", tags=["web"])

    def session_secret() -> str:
        return str(getattr(application.settings, "web_session_secret", "") or "")

    def require_session(request: Request) -> str:
        secret = session_secret()
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="Web session secret is not configured",
            )
        try:
            return verify(request.cookies.get(COOKIE_NAME, ""), secret)
        except SessionError as exc:
            raise HTTPException(status_code=401, detail="unauthorized") from exc

    @router.post("/session")
    def sign_in(
        payload: SignInRequest,
        request: Request,
        response: Response,
    ) -> dict[str, object]:
        secret = session_secret()
        if not secret:
            raise HTTPException(
                status_code=503,
                detail="Web session secret is not configured",
            )
        person = application.web.sign_in.sign_in(payload.name, payload.code)
        if person is None:
            raise HTTPException(status_code=401, detail="invalid_credentials")
        response.set_cookie(
            COOKIE_NAME,
            issue(person.person_id, secret),
            max_age=DEFAULT_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
            path="/",
        )
        return {"person_id": person.person_id}

    @router.delete("/session")
    def sign_out(response: Response) -> dict[str, str]:
        response.delete_cookie(COOKIE_NAME, path="/")
        return {"status": "signed_out"}

    @router.get("/today")
    def today(person_id: str = Depends(require_session)) -> dict[str, object]:
        payload = application.web.today.today(person_id)
        if payload is None:
            raise HTTPException(status_code=401, detail="unauthorized")
        return payload

    @router.post("/work-logs")
    def submit_work_log(
        payload: WorkLogRequest,
        person_id: str = Depends(require_session),
    ) -> dict[str, object]:
        result = application.submissions.submit(
            SubmitWorkLog(
                person_id=person_id,
                department_ids=payload.department_ids,
                require_department_selection=True,
                progress=payload.progress,
                difficulties=payload.difficulties,
                reflection=payload.reflection,
                other=payload.other,
            )
        )
        if result.code != "OK":
            raise HTTPException(
                status_code=SUBMIT_LOG_STATUS.get(result.code, 400),
                detail=result.code,
            )
        return result.model_dump(mode="json")

    @router.post("/reviews")
    def submit_review(
        payload: ReviewRequest,
        person_id: str = Depends(require_session),
    ) -> dict[str, object]:
        result = application.reviews.submit(
            SubmitReview(
                person_id=person_id,
                item_id=payload.item_id,
                decision=payload.decision,
                edited=payload.edited(),
            )
        )
        code = str(result.get("code", ""))
        if code != "OK":
            raise HTTPException(
                status_code=SUBMIT_REVIEW_STATUS.get(code, 400),
                detail=code,
            )
        return result

    return router


def mount_web_assets(app: FastAPI) -> None:
    """把前端静态资源挂到 /static，根路径返回 index.html。"""
    if not STATIC_DIR.is_dir():
        return
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")
