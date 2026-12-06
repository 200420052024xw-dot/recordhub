from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from uuid import uuid4

from pydantic import Field

from recordhub.internal.kernel import SHANGHAI, Clock, StrictModel
from recordhub.internal.organization import Organization, OrganizationDirectory, Person
from recordhub.internal.worklog.models import (
    SubmissionWriteResult,
    WorkLogSubmission,
    submission_key,
)
from recordhub.internal.worklog.ports import (
    SubmissionInbox,
    SubmissionWriter,
)


SUPPORTED_ROLES = frozenset({"基层学生", "骨干学生"})

OK = "OK"
CLOSED = "CLOSED"
EMPTY_CONTENT = "EMPTY_CONTENT"
NO_PERSON = "NO_PERSON"
PERSON_ID_UNKNOWN = "PERSON_ID_UNKNOWN"
ROLE_NOT_SUPPORTED = "ROLE_NOT_SUPPORTED"
DEPARTMENT_UNKNOWN = "DEPARTMENT_UNKNOWN"

_SCOPE_BY_ROLE = {
    "基层学生": "self",
    "骨干学生": "group",
    "部长": "department",
    "团队负责人": "all",
}


class SubmissionPolicy(StrictModel):
    submit_opens_at: str
    submit_closes_at: str
    archive_at: str


class SubmitWorkLog(StrictModel):
    name: str | None = None
    person_id: str | None = None
    # None = 交一份，写回时按该人全部任职部门扇出成多条日志。
    department_ids: list[str] | None = None
    require_department_selection: bool = False
    progress: str = ""
    difficulties: str = ""
    reflection: str = ""
    other: str = ""

    def content_is_empty(self) -> bool:
        return not any(
            value.strip()
            for value in (
                self.progress,
                self.difficulties,
                self.reflection,
                self.other,
            )
        )


class SubmissionResult(StrictModel):
    code: str
    person_id: str | None = None
    name: str | None = None
    role: str | None = None
    department_name: str | None = None
    department_id: str | None = None
    departments: list[dict[str, object]] = Field(default_factory=list)
    submitted_department_ids: list[str] = Field(default_factory=list)
    # 本次没覆盖、但今天已经有内容的部门：这些部门仍是旧日志。
    not_covered: list[str] = Field(default_factory=list)
    submit_window: dict[str, object] | None = None
    log_date: str | None = None
    archive_at: str | None = None
    next_open_at: str | None = None


def submittable_departments(person: Person, organization: Organization) -> list[str]:
    """可提交日志的部门：这个人担任基层或骨干的、且仍在编的部门。"""
    departments = organization.department_map()
    return sorted(
        {
            membership.department_id
            for membership in person.membership_list()
            if membership.role in SUPPORTED_ROLES
            and membership.department_id in departments
            and departments[membership.department_id].active
        }
    )


def _member_roles(person: Person) -> set[str]:
    roles = {person.role} if person.role else set()
    roles.update(item.role for item in person.membership_list())
    return roles


def _department_name(person: Person, organization: Organization) -> str:
    department = organization.department_map().get(person.department_id or "")
    return department.name if department else ""


def _departments(person: Person, organization: Organization) -> list[dict[str, object]]:
    departments = organization.department_map()
    return [
        {
            "department_id": membership.department_id,
            "department_name": departments[membership.department_id].name,
            "role": membership.role,
            "primary": membership.primary,
            "scope": _SCOPE_BY_ROLE.get(membership.role, "self"),
        }
        for membership in person.membership_list()
        if membership.department_id in departments
    ]


def _moment(day, clock: str) -> datetime:
    hour, minute = (int(part) for part in clock.split(":", 1))
    return datetime.combine(day, time(hour, minute), SHANGHAI)


class WorkLogSubmissionService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        inbox: SubmissionInbox,
        writer: SubmissionWriter | None,
        policy: SubmissionPolicy,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.inbox = inbox
        self.writer = writer
        self.policy = policy

    def resolve(self, name: str) -> SubmissionResult:
        organization = self.organization.get()
        matches = organization.persons_named(name)
        if len(matches) != 1:
            return SubmissionResult(code=NO_PERSON, name=name.strip())
        person = matches[0]
        if not (_member_roles(person) & SUPPORTED_ROLES):
            return SubmissionResult(
                code=ROLE_NOT_SUPPORTED,
                person_id=person.person_id,
                name=person.name,
                role=person.role,
            )
        return SubmissionResult(
            code=OK,
            person_id=person.person_id,
            name=person.name,
            role=person.role,
            department_name=_department_name(person, organization),
            departments=_departments(person, organization),
            submit_window=self.submit_window(),
        )

    def submit(self, request: SubmitWorkLog) -> SubmissionResult:
        organization = self.organization.get()
        person, failure = self._identify(request, organization)
        if failure is not None:
            return failure
        assert person is not None
        window = self.submit_window()
        if window["state"] == "closed":
            return SubmissionResult(
                code=CLOSED,
                person_id=person.person_id,
                next_open_at=str(window["next_open_at"]),
            )
        if request.content_is_empty():
            return SubmissionResult(code=EMPTY_CONTENT, person_id=person.person_id)
        targets = self._target_departments(person, organization)
        selected = request.department_ids
        if selected is None and request.require_department_selection and len(targets) > 1:
            return SubmissionResult(code="DEPARTMENT_REQUIRED", person_id=person.person_id)
        if not targets or (selected is not None and (not selected or any(item not in targets for item in selected))):
            return SubmissionResult(
                code=DEPARTMENT_UNKNOWN,
                person_id=person.person_id,
                name=person.name,
            )
        now = self.clock.now().astimezone(SHANGHAI)
        destination_ids = list(dict.fromkeys(selected if selected is not None else targets))
        # 本次没覆盖、但今天已经有内容的部门：这些部门仍是旧日志，要提醒用户。
        # 只报当前还能提交的部门：已经停用或不再任职的部门不用再提醒。
        not_covered = sorted(
            (
                {
                    item.department_id
                    for item in self.inbox.pending(now.date()).values()
                    if item.person_id == person.person_id and item.department_id
                }
                & set(targets)
            )
            - set(destination_ids)
        )
        submission = WorkLogSubmission(
            submission_id=str(uuid4()),
            person_id=person.person_id,
            name=person.name,
            role=person.role,
            department_name=_department_name(person, organization),
            department_id=None,
            submitted_at=now.astimezone(timezone.utc),
            target_date=now.date(),
            progress=request.progress.strip(),
            difficulties=request.difficulties.strip(),
            reflection=request.reflection.strip(),
            other=request.other.strip(),
        )
        if self.writer is None or request.department_ids is not None:
            rows = [
                submission.model_copy(update={"submission_id": str(uuid4()), "department_id": target})
                for target in sorted(destination_ids)
            ]
            self.inbox.save_many(rows)
        else:
            self.inbox.save(submission)
        return SubmissionResult(
            code=OK,
            person_id=person.person_id,
            name=person.name,
            role=person.role,
            department_name=submission.department_name,
            submitted_department_ids=destination_ids,
            not_covered=not_covered,
            log_date=submission.target_date.isoformat(),
            archive_at=self._archive_at(submission.target_date),
        )

    def submit_window(self, now: datetime | None = None) -> dict[str, object]:
        current = now or self.clock.now().astimezone(SHANGHAI)
        opens = _moment(current.date(), self.policy.submit_opens_at)
        # 关闭时间按「最后一分钟」理解：配置 23:59 表示 23:59:59 之前都能提交。
        closes = _moment(current.date(), self.policy.submit_closes_at) + timedelta(
            minutes=1
        )
        if opens <= current < closes:
            state, next_open = "open", opens
        elif current < opens:
            state, next_open = "closed", opens
        else:
            state, next_open = "closed", opens + timedelta(days=1)
        return {
            "state": state,
            "opens_at": self.policy.submit_opens_at,
            "closes_at": self.policy.submit_closes_at,
            "next_open_at": next_open.isoformat(),
        }

    def pending(self, target_date) -> dict[str, WorkLogSubmission]:
        return self.inbox.pending(target_date)

    def flush(self, target_date) -> tuple[int, dict[str, str]]:
        if self.writer is None:
            return 0, {}
        pending = self.inbox.pending(target_date)
        if not pending:
            return 0, {}
        result = self.writer.write(
            target_date,
            pending,
            self.organization.get(),
        )
        for key in result.written_keys:
            submission = pending.get(key)
            if submission is not None:
                self.inbox.discard(submission)
        return len(result.written_keys), result.issues

    def _identify(
        self,
        request: SubmitWorkLog,
        organization: Organization,
    ) -> tuple[Person | None, SubmissionResult | None]:
        person_id = (request.person_id or "").strip()
        name = (request.name or "").strip()
        if person_id:
            person = organization.person_map().get(person_id)
            if (
                person is None
                or not person.active
                or (name and person.name.strip() != name)
            ):
                return None, SubmissionResult(
                    code=PERSON_ID_UNKNOWN,
                    person_id=person_id,
                )
        else:
            matches = organization.persons_named(name)
            if len(matches) != 1:
                return None, SubmissionResult(code=NO_PERSON, name=name)
            person = matches[0]
        if not (_member_roles(person) & SUPPORTED_ROLES):
            return None, SubmissionResult(
                code=ROLE_NOT_SUPPORTED,
                person_id=person.person_id,
                name=person.name,
                role=person.role,
            )
        return person, None

    def _archive_at(self, target_date) -> str:
        return _moment(target_date + timedelta(days=1), self.policy.archive_at).isoformat()

    @staticmethod
    def _target_departments(person: Person, organization: Organization) -> list[str]:
        """可提交日志的部门：与网页端「今日」页共用同一口径。"""
        return submittable_departments(person, organization)
