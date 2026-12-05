from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.organization import Person
from recordhub.internal.worklog.models import DailySnapshot, FinalEvaluation
from recordhub.internal.worklog.snapshot import SnapshotBuilder


ROLE_TITLES = {
    "部长": "老师",
    "团队负责人": "老师",
    "管理员": "老师",
    "骨干学生": "同学",
}
UNPARSED_IMPROVEMENT = "详情见「肯定之处_AI」"
FAILED_EVALUATION_TEXT = "AI 评价失败，请人工补评"


def date_cn(target_date: date) -> str:
    return f"{target_date.month}月{target_date.day}日"


def greeting(person: Person) -> str:
    return f"{person.name}{ROLE_TITLES.get(person.role, '')}，"


def review_day_datetime(target_date: date) -> datetime:
    return datetime.combine(target_date + timedelta(days=1), time.min, SHANGHAI)


def deadline(target_date: date, clock: str) -> datetime | None:
    if not clock:
        return None
    hour, minute = (int(value) for value in clock.split(":", 1))
    return datetime.combine(
        target_date + timedelta(days=1),
        time(hour, minute),
        SHANGHAI,
    )


def evaluator_scopes(
    snapshot: DailySnapshot,
) -> dict[str, tuple[list[str], list[str]]]:
    organization = snapshot.organization
    people = organization.person_map()
    departments = organization.department_map()
    roles = SnapshotBuilder.roles
    expected: dict[str, dict[str, str]] = defaultdict(dict)
    missing: dict[str, dict[str, str]] = defaultdict(dict)
    for person in organization.persons:
        if not person.active:
            continue
        for membership in person.membership_list():
            if membership.role not in roles:
                continue
            leader = people.get(membership.leader_id or "")
            if (
                leader is None
                or not leader.active
                or leader.person_id == person.person_id
            ):
                continue
            leader_membership = organization.membership(
                leader.person_id,
                membership.department_id,
            )
            if (
                leader_membership is None
                or leader_membership.role != roles[membership.role]
            ):
                continue
            department = departments.get(membership.department_id)
            label = f"{department.name}·{person.name}" if department else person.name
            key = (person.person_id, membership.department_id)
            expected[leader.person_id][key] = label
            status = snapshot.submission_status.get(person.person_id)
            submitted_here = status is not None and (
                membership.department_id in status.department_ids
            )
            if not submitted_here:
                missing[leader.person_id][key] = label
    return {
        evaluator_id: (
            [items[key] for key in sorted(items)],
            [missing[evaluator_id][key] for key in sorted(missing[evaluator_id])],
        )
        for evaluator_id, items in expected.items()
    }


@dataclass(frozen=True, slots=True)
class HumanEvaluationChoice:
    record_id: str
    submitted_at: datetime | None
    evaluation: FinalEvaluation


def _is_later(candidate: HumanEvaluationChoice, current: HumanEvaluationChoice) -> bool:
    if candidate.submitted_at is None or current.submitted_at is None:
        return candidate.submitted_at is not None
    if candidate.submitted_at != current.submitted_at:
        return candidate.submitted_at > current.submitted_at
    return candidate.record_id > current.record_id


def choose_latest_human_evaluations(
    entries: list[tuple[str, HumanEvaluationChoice]],
) -> tuple[dict[str, HumanEvaluationChoice], dict[str, list[HumanEvaluationChoice]]]:
    selected: dict[str, HumanEvaluationChoice] = {}
    superseded: dict[str, list[HumanEvaluationChoice]] = defaultdict(list)
    for key, choice in entries:
        current = selected.get(key)
        if current is None:
            selected[key] = choice
            continue
        if choice.evaluation == current.evaluation:
            continue
        if _is_later(choice, current):
            selected[key] = choice
            superseded[key].append(current)
        else:
            superseded[key].append(choice)
    return selected, dict(superseded)


def timestamp_text(value: datetime | None) -> str:
    return value.isoformat() if value is not None else "无评价时间"
