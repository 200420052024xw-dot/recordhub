from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import ConfigDict, Field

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


class IdentityRequest(StrictModel):
    name: str = Field(min_length=1, max_length=32)


class PreviousEvaluationRequest(StrictModel):
    person_id: str = Field(min_length=1, max_length=64)


class QueryRequest(StrictModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    person_id: str = Field(min_length=1, max_length=64)
    mode: Literal["view", "review"]
    target: QueryTarget | None = None
    range: DateRange | None = None
    content: Literal["logs", "stage"] = "logs"
    cursor: str | None = None


class PendingReviewRequest(StrictModel):
    person_id: str = Field(min_length=1, max_length=64)
    kind: Literal["log", "monthly", "stage"] = "log"
    cursor: str | None = None


class SubmitReviewRequest(StrictModel):
    person_id: str = Field(min_length=1, max_length=64)
    item_id: str = Field(min_length=1, max_length=128)
    decision: Literal["accept", "edit"]
    edited: EditedReview | None = None


class SubmitWorkLogRequest(SubmitWorkLog):
    pass
