from __future__ import annotations

from datetime import date, timedelta
from typing import Literal, Protocol

from pydantic import ConfigDict, Field

from recordhub.internal.kernel import SHANGHAI, Clock, StrictModel
from recordhub.internal.organization import Organization, OrganizationDirectory, Person
from recordhub.internal.organization.access import (
    ROLE_BACKBONE,
    ROLE_LEADER,
    ROLE_MINISTER,
    QueryTarget,
    ScopeResolver,
    member_roles,
    scope_of,
    widest_scope,
)
from recordhub.internal.worklog.final_evaluation import render_final_evaluation
from recordhub.internal.worklog.models import DailySnapshot
from recordhub.internal.worklog.ports import WorkLogRepository, WorkLogSubmissionGateway


class DateRange(StrictModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    shortcut: str | None = None
    from_: date | None = Field(default=None, alias="from")
    to: date | None = None


class QueryWorkLogs(StrictModel):
    person_id: str
    mode: Literal["view", "review"]
    target: QueryTarget | None = None
    range: DateRange | None = None
    content: Literal["logs", "stage"] = "logs"
    offset: int = 0
    page_size: int = 50


class StageRecord(StrictModel):
    item_id: str
    date: date
    name: str
    sections: tuple[dict[str, object], ...]


class SnapshotSource(Protocol):
    def snapshots(self, start: date, end: date) -> dict[date, DailySnapshot]: ...


class StageSource(Protocol):
    def read(
        self,
        start: date,
        end: date,
        *,
        department_ids: set[str] | None,
        include_team: bool,
    ) -> list[StageRecord]: ...


SHORTCUTS = frozenset(
    {
        "today",
        "yesterday",
        "day_before_yesterday",
        "this_week",
        "last_week",
        "last_7_days",
        "last_30_days",
        "this_month",
        "last_month",
    }
)
MAX_WINDOW_DAYS = 31
STAGE_ROLES = frozenset({ROLE_MINISTER, ROLE_LEADER})
REVIEW_ROLES = frozenset({ROLE_BACKBONE, ROLE_MINISTER, ROLE_LEADER})


def _shortcut(name: str, today: date) -> tuple[date, date]:
    if name == "today":
        return today, today
    if name == "yesterday":
        day = today - timedelta(days=1)
        return day, day
    if name == "day_before_yesterday":
        day = today - timedelta(days=2)
        return day, day
    if name == "this_week":
        return today - timedelta(days=today.weekday()), today
    if name == "last_week":
        monday = today - timedelta(days=today.weekday())
        return monday - timedelta(days=7), monday - timedelta(days=1)
    if name == "last_7_days":
        return today - timedelta(days=6), today
    if name == "last_30_days":
        return today - timedelta(days=29), today
    if name == "this_month":
        return today.replace(day=1), today
    if name == "last_month":
        last_day = today.replace(day=1) - timedelta(days=1)
        return last_day.replace(day=1), last_day
    raise ValueError("RANGE_INVALID")


def resolve_window(spec: DateRange | None, *, today: date) -> tuple[date, date]:
    if spec is None:
        raise ValueError("RANGE_INVALID")
    shortcut = (spec.shortcut or "").strip()
    has_explicit = spec.from_ is not None or spec.to is not None
    if shortcut and has_explicit:
        raise ValueError("RANGE_INVALID")
    if shortcut:
        start, end = _shortcut(shortcut, today)
    elif spec.from_ is not None and spec.to is not None:
        start, end = spec.from_, spec.to
    else:
        raise ValueError("RANGE_INVALID")
    if start > end:
        raise ValueError("RANGE_INVALID")
    if (end - start).days + 1 > MAX_WINDOW_DAYS:
        raise ValueError("RANGE_TOO_LARGE")
    return start, end


def clamp_view_window(start: date, end: date, *, today: date) -> tuple[date, date]:
    end = min(end, today - timedelta(days=1))
    if start > end:
        raise ValueError("RANGE_INVALID")
    return start, end


class WorkLogQueryService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        logs: WorkLogRepository,
        snapshots: SnapshotSource,
        stages: StageSource,
        submissions: WorkLogSubmissionGateway | None,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.logs = logs
        self.snapshots = snapshots
        self.stages = stages
        self.submissions = submissions

    def identity(self, name: str) -> dict[str, object]:
        organization = self.organization.get()
        matches = organization.persons_named(name)
        if not matches:
            return {"code": "NO_PERSON", "name": name.strip()}
        if len(matches) > 1:
            return {"code": "DUPLICATE_NAME", "name": name.strip()}
        person = matches[0]
        departments = organization.department_map()
        memberships = []
        for membership in person.membership_list():
            department = departments.get(membership.department_id)
            if department is None:
                continue
            memberships.append(
                {
                    "department_id": membership.department_id,
                    "department_name": department.name,
                    "role": membership.role,
                    "primary": membership.primary,
                    "scope": scope_of(membership.role),
                }
            )
        primary = departments.get(person.department_id or "")
        return {
            "code": "OK",
            "person_id": person.person_id,
            "name": person.name,
            "role": person.role,
            "department_name": primary.name if primary else "",
            "scope": widest_scope(person),
            "departments": memberships,
        }

    def previous_evaluation(self, person_id: str) -> dict[str, object]:
        organization = self.organization.get()
        person = organization.person_map().get(person_id)
        if person is None or not person.active:
            return {"code": "NO_PERSON", "person_id": person_id}
        today = self.clock.now().astimezone(SHANGHAI).date()
        snapshots = self.snapshots.snapshots(today - timedelta(days=31), today - timedelta(days=1))
        for day in sorted(snapshots, reverse=True):
            snapshot = snapshots[day]
            for log in sorted(snapshot.logs, key=lambda item: item.submitted_at, reverse=True):
                if log.person_id != person_id:
                    continue
                evaluation = render_final_evaluation(snapshot, log.log_id)
                if evaluation:
                    return {
                        "code": "OK",
                        "person_id": person_id,
                        "date": day.isoformat(),
                        "evaluation": evaluation,
                    }
        return {"code": "OK", "person_id": person_id, "date": None, "evaluation": ""}

    def query(self, request: QueryWorkLogs) -> dict[str, object]:
        organization = self.organization.get()
        person = organization.person_map().get(request.person_id)
        if person is None or not person.active:
            return {"code": "NO_PERSON", "person_id": request.person_id}
        today = self.clock.now().astimezone(SHANGHAI).date()
        resolver = ScopeResolver(organization)
        if request.content == "stage":
            return self._stage(request, organization, person, resolver, today)
        return self._logs(request, organization, person, resolver, today)

    def _logs(
        self,
        request: QueryWorkLogs,
        organization: Organization,
        person: Person,
        resolver: ScopeResolver,
        today: date,
    ) -> dict[str, object]:
        roles = member_roles(person)
        if request.mode == "review" and not roles & REVIEW_ROLES:
            return {"code": "ROLE_NOT_ALLOWED", "person_id": person.person_id}
        start, end = resolve_window(request.range, today=today)
        if request.mode == "view":
            start, end = clamp_view_window(start, end, today=today)
        try:
            target_ids = resolver.resolve_target(request.target, person)
        except ValueError as exc:
            return {"code": str(exc), "person_id": person.person_id}
        logs, _ = self.logs.logs_in_window(start, end, organization)
        snapshots = self.snapshots.snapshots(start, end)
        people = organization.person_map()
        items: list[dict[str, object]] = []
        submitted = 0
        for log in sorted(logs, key=lambda item: (item.submitted_at, item.log_id)):
            if log.person_id not in target_ids:
                continue
            submitted += 1
            day = log.submitted_at.astimezone(SHANGHAI).date()
            snapshot = snapshots.get(day)
            evaluation = render_final_evaluation(snapshot, log.log_id) if snapshot else ""
            items.append(
                {
                    "item_id": log.log_id,
                    "date": day.isoformat(),
                    "name": people[log.person_id].name if log.person_id in people else log.person_id,
                    "log": {
                        "progress": log.progress,
                        "difficulties": log.difficulties,
                        "reflection": log.reflection,
                        "other": log.other,
                    },
                    "evaluation": evaluation,
                }
            )
        if request.mode == "review" and end >= today and self.submissions is not None:
            items.extend(self._pending_items(today, organization))
        expected = len(target_ids) * ((end - start).days + 1)
        return self._respond(
            start,
            end,
            {
                "persons": len(target_ids),
                "days": (end - start).days + 1,
                "submitted": submitted,
                "missing": max(expected - submitted, 0),
            },
            self._roster(organization, target_ids),
            items,
            request,
        )

    def _pending_items(self, today: date, organization: Organization) -> list[dict[str, object]]:
        if self.submissions is None:
            return []
        people = organization.person_map()
        return [
            {
                "item_id": submission.submission_id,
                "date": today.isoformat(),
                "name": people[submission.person_id].name
                if submission.person_id in people
                else submission.name,
                "log": {
                    "progress": submission.progress,
                    "difficulties": submission.difficulties,
                    "reflection": submission.reflection,
                    "other": submission.other,
                },
                "evaluation": "",
            }
            for _, submission in sorted(self.submissions.pending(today).items())
        ]

    def _stage(
        self,
        request: QueryWorkLogs,
        organization: Organization,
        person: Person,
        resolver: ScopeResolver,
        today: date,
    ) -> dict[str, object]:
        if not (member_roles(person) & STAGE_ROLES):
            return {"code": "CONTENT_NOT_SUPPORTED", "person_id": person.person_id}
        start, end = resolve_window(request.range, today=today)
        start, end = clamp_view_window(start, end, today=today)
        try:
            target_ids = resolver.resolve_target(request.target, person)
        except ValueError as exc:
            return {"code": str(exc), "person_id": person.person_id}
        narrowed = request.target is not None and request.target.type != "self"
        if ROLE_LEADER in member_roles(person) and not narrowed:
            department_ids, include_team = None, True
        else:
            department_ids, include_team = resolver.department_ids(target_ids), False
        records = self.stages.read(
            start,
            end,
            department_ids=department_ids,
            include_team=include_team,
        )
        items = [
            {
                "item_id": record.item_id,
                "date": record.date.isoformat(),
                "name": record.name,
                "kind": "stage",
                "sections": [dict(section) for section in record.sections],
            }
            for record in records
        ]
        return self._respond(
            start,
            end,
            {
                "persons": len({record.name for record in records}),
                "days": (end - start).days + 1,
                "submitted": len(items),
                "missing": 0,
            },
            [],
            items,
            request,
        )

    @staticmethod
    def _roster(organization: Organization, target_ids: set[str]) -> list[dict[str, object]]:
        people = organization.person_map()
        departments = organization.department_map()
        roster = []
        for person_id in sorted(target_ids):
            person = people.get(person_id)
            if person is None or not person.active:
                continue
            department = departments.get(person.department_id or "")
            roster.append(
                {
                    "person_id": person.person_id,
                    "name": person.name,
                    "role": person.role,
                    "department_name": department.name if department else "",
                }
            )
        return roster

    @staticmethod
    def _respond(
        start: date,
        end: date,
        summary: dict[str, object],
        roster: list[dict[str, object]],
        items: list[dict[str, object]],
        request: QueryWorkLogs,
    ) -> dict[str, object]:
        page = items[request.offset : request.offset + request.page_size]
        next_offset = request.offset + request.page_size
        return {
            "code": "OK",
            "range": {"from": start.isoformat(), "to": end.isoformat()},
            "summary": summary,
            "roster": roster,
            "items": page,
            "next_offset": next_offset if next_offset < len(items) else None,
        }
