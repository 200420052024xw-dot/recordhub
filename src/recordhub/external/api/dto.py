from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field

from recordhub.internal.kernel import StrictModel
from recordhub.internal.organization import Membership, Person
from recordhub.internal.organization.access import QueryTarget
from recordhub.internal.worklog.query import DateRange
from recordhub.internal.worklog.review import EditedReview
from recordhub.internal.worklog.submission import SubmitWorkLog


class NotificationSendRequest(StrictModel):
    dates: list[date] = Field(min_length=1, max_length=31)
    workflow: Literal["all", "worklog", "periodic_analysis"] = "all"
    message_type: Literal["all", "review", "report"] = "all"
    kind: Literal["all", "stage", "monthly", "weekly"] = "all"
    confirm_unsent: bool = False


class PersonCreateRequest(StrictModel):
    person_id: str
    name: str
    role: str
    department_id: str | None = None
    leader_id: str | None = None
    wecom_account: str = "default"
    wecom_userid: str | None = None
    active: bool = True

    def to_person(self) -> Person:
        department_id = (self.department_id or "").strip() or None
        role = self.role.strip()
        return Person(
            person_id=self.person_id.strip(),
            name=self.name.strip(),
            role=role,
            department_id=department_id,
            leader_id=(self.leader_id or "").strip() or None,
            memberships=(
                [
                    Membership(
                        department_id=department_id,
                        role=role,
                        leader_id=(self.leader_id or "").strip() or None,
                        primary=True,
                    )
                ]
                if department_id
                else []
            ),
            wecom_account=self.wecom_account.strip() or "default",
            wecom_userid=(self.wecom_userid or "").strip() or None,
            active=self.active,
        )


class PersonUpdateRequest(StrictModel):
    name: str | None = None
    role: str | None = None
    department_id: str | None = None
    leader_id: str | None = None
    wecom_account: str | None = None
    wecom_userid: str | None = None
    active: bool | None = None

    def changes(self) -> dict[str, object]:
        return self.model_dump(exclude_unset=True)


class WorkBuddyAuthRequest(StrictModel):
    """机器人侧的身份：姓名 + 手机号后四位。

    两侧都按「姓名 + 后四位」认定同一个人，认不准就是认不准。
    """

    name: str = Field(min_length=1, max_length=32)
    code: str = Field(min_length=1, max_length=32)


class VerifyRequest(WorkBuddyAuthRequest):
    pass


class ReviewsPendingRequest(WorkBuddyAuthRequest):
    pass


class BotSubmitReviewRequest(WorkBuddyAuthRequest):
    item_id: str = Field(min_length=1, max_length=128)
    decision: Literal["accept", "edit"]
    edited: EditedReview | None = None


class SubmitWorkLogRequest(SubmitWorkLog):
    # person_id 留给网页端；机器人路由按姓名 + 后四位认人，不认请求体里的 person_id。
    name: str = Field(min_length=1, max_length=32)
    code: str = Field(min_length=1, max_length=32)


class LogsQueryRequest(WorkBuddyAuthRequest):
    target: QueryTarget | None = None
    range: DateRange
    # 负数偏移会翻到列表前面去，直接判非法。
    offset: int = Field(default=0, ge=0)
