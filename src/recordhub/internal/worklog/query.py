from __future__ import annotations

from datetime import date, timedelta
from typing import Protocol

from pydantic import ConfigDict, Field

from recordhub.internal.kernel import SHANGHAI, Clock, StrictModel
from recordhub.internal.organization import Organization, OrganizationDirectory
from recordhub.internal.organization.access import QueryTarget, ScopeResolver
from recordhub.internal.worklog.models import DailySnapshot
from recordhub.internal.worklog.ports import WorkLogRepository

# 查询口径：窗口不设上限，shortcut="all" 覆盖全部历史。
ALL_TIME_START = date(2000, 1, 1)


class DateRange(StrictModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    shortcut: str | None = None
    from_: date | None = Field(default=None, alias="from")
    to: date | None = None


class QueryWorkLogs(StrictModel):
    person_id: str
    target: QueryTarget | None = None
    range: DateRange
    offset: int = 0
    page_size: int = 50


class StageRecord(StrictModel):
    item_id: str
    date: date
    name: str
    sections: tuple[dict[str, object], ...]


class SnapshotSource(Protocol):
    def snapshots(self, start: date, end: date) -> dict[date, DailySnapshot]: ...


def _shortcut(name: str, today: date) -> tuple[date, date]:
    if name == "all":
        return ALL_TIME_START, today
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
    return start, end


class WorkLogQueryService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        logs: WorkLogRepository,
        snapshots: SnapshotSource,
        start_date: date | None = None,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.logs = logs
        self.snapshots = snapshots
        # 系统正式启用日：「所有时间」从这天算，之前的日子不算应交。
        self.start_date = start_date

    def query(self, request: QueryWorkLogs) -> dict[str, object]:
        organization = self.organization.get()
        person = organization.person_map().get(request.person_id)
        if person is None or not person.active:
            return {"code": "NO_PERSON", "person_id": request.person_id}
        today = self.clock.now().astimezone(SHANGHAI).date()
        all_time = (request.range.shortcut or "").strip() == "all"
        try:
            start, end = resolve_window(request.range, today=today)
        except ValueError as exc:
            return {"code": str(exc), "person_id": person.person_id}
        resolver = ScopeResolver(organization)
        try:
            target_ids = resolver.resolve_target(request.target, person)
        except ValueError as exc:
            return {"code": str(exc), "person_id": person.person_id}
        logs, _ = self.logs.logs_in_window(start, end, organization)
        if all_time:
            # 「所有时间」不是从 2000 年算起：系统启用日之前没有应交义务。
            # 配了启用日就用它，没配就退回数据里最早的一条记录。
            first = min(
                (
                    log.submitted_at.astimezone(SHANGHAI).date()
                    for log in logs
                    if log.person_id in target_ids
                ),
                default=None,
            )
            if self.start_date is not None:
                start = self.start_date
            elif first is not None:
                start = first
            else:
                start = today
            if start > today:
                # 启用日还没到：没有应交的区间。
                return self._respond(
                    start,
                    today,
                    {
                        "persons": len(target_ids),
                        "days": 0,
                        "submitted": 0,
                        "missing": 0,
                    },
                    self._roster(organization, target_ids),
                    [],
                    request,
                )
            logs = [
                log
                for log in logs
                if log.submitted_at.astimezone(SHANGHAI).date() >= start
            ]
        # 只为真正有提交的日期取快照：全量窗口下逐日合成快照不可接受。
        snapshots: dict[date, DailySnapshot] = {}
        for day in sorted({log.submitted_at.astimezone(SHANGHAI).date() for log in logs}):
            snapshots.update(self.snapshots.snapshots(day, day))
        people = organization.person_map()
        items: list[dict[str, object]] = []
        submitted = 0
        for log in sorted(logs, key=lambda item: (item.submitted_at, item.log_id)):
            if log.person_id not in target_ids:
                continue
            submitted += 1
            day = log.submitted_at.astimezone(SHANGHAI).date()
            snapshot = snapshots.get(day)
            # 只有定稿链写回的评语才算数（快照的 final_evaluations）。
            evaluation = (
                (snapshot.final_evaluations or {}).get(log.log_id, "")
                if snapshot
                else ""
            )
            items.append(
                {
                    "item_id": log.log_id,
                    "date": day.isoformat(),
                    "name": people[log.person_id].name if log.person_id in people else log.person_id,
                    "status": "final" if evaluation else "submitted",
                    "log": {
                        "progress": log.progress,
                        "difficulties": log.difficulties,
                        "reflection": log.reflection,
                        "other": log.other,
                    },
                    "evaluation": evaluation,
                }
            )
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
