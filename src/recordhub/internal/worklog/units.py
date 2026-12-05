from __future__ import annotations

from recordhub.internal.organization import Organization
from recordhub.internal.worklog.models import (
    AiEvaluationState,
    DailySnapshot,
    LogEvaluationState,
)


def unit_key(log_id: str, evaluator_id: str) -> str:
    return f"{log_id}:{evaluator_id}"


def ai_for(snapshot: DailySnapshot, log_id: str) -> AiEvaluationState | None:
    return snapshot.ai_evaluations.get(log_id)


def units_for_log(snapshot: DailySnapshot, log_id: str) -> list[LogEvaluationState]:
    return sorted(
        (unit for unit in snapshot.evaluation_units.values() if unit.log_id == log_id),
        key=lambda unit: (min(unit.department_ids or [""]), unit.evaluator_id),
    )


def units_closed_for(
    snapshot: DailySnapshot,
    evaluator_id: str,
    department_id: str,
) -> bool:
    units = [
        unit
        for unit in snapshot.evaluation_units.values()
        if unit.evaluator_id == evaluator_id and department_id in unit.department_ids
    ]
    return all(unit.status.value == "CONFIRMED" for unit in units)


def ai_text(snapshot: DailySnapshot, log_id: str) -> tuple[str, str] | None:
    ai = ai_for(snapshot, log_id)
    if ai is None or ai.fallback == "failed":
        return None
    positive = (ai.positive_ai or "").strip()
    improvement = (ai.improvement_ai or "").strip()
    if not positive or not improvement:
        return None
    return positive, improvement


def effective_text(
    snapshot: DailySnapshot,
    unit: LogEvaluationState,
) -> tuple[str, str, str]:
    positive = (unit.positive_final or "").strip()
    improvement = (unit.improvement_final or "").strip()
    if (
        unit.source == "HUMAN"
        and unit.status.value == "CONFIRMED"
        and positive
        and improvement
    ):
        return "HUMAN", positive, improvement
    fallback = ai_text(snapshot, unit.log_id)
    if fallback is not None:
        return "AI", fallback[0], fallback[1]
    return "FAILED", "", ""


def evaluation_table_for(
    unit: LogEvaluationState,
    organization: Organization,
) -> str:
    person = organization.person_map().get(unit.person_id)
    roles: set[str] = set()
    if person is not None:
        for department_id in unit.department_ids:
            membership = organization.membership(unit.person_id, department_id)
            if membership is not None:
                roles.add(membership.role)
        if not roles:
            roles.add(person.role)
    if roles == {"骨干学生"}:
        return "human_evaluations"
    if roles == {"基层学生"} or not roles:
        return "human_evaluations_backbone"
    raise ValueError(
        f"评价单元 {unit.log_id} 的被评价人「{unit.person_id}」"
        "在多个部门角色不同，无法选择人工评价表"
    )
