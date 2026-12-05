from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from recordhub.internal.organization import Organization
from recordhub.internal.worklog.models import (
    AiEvaluationState,
    DailySnapshot,
    EvaluatorProgress,
    LogEvaluationState,
    SubmissionStatus,
    WorkLog,
)
from recordhub.internal.worklog.units import unit_key


class SnapshotBuilder:
    roles = {"基层学生": "骨干学生", "骨干学生": "部长"}

    def build(
        self,
        *,
        workflow_run_id: str,
        target_date: date,
        organization: Organization,
        logs: list[WorkLog],
        now: datetime,
    ) -> DailySnapshot:
        people = organization.person_map()
        if len(people) != len(organization.persons):
            raise ValueError("人员编号重复，不能冻结当日组织关系")
        log_ids = [log.log_id for log in logs]
        if len(set(log_ids)) != len(log_ids):
            raise ValueError("同一天存在重复日志编号")
        for log in logs:
            if ":" in log.log_id:
                raise ValueError(f"日志编号不能包含冒号：{log.log_id}")
        logs_by_person: dict[str, list[WorkLog]] = defaultdict(list)
        for log in logs:
            if log.person_id not in people:
                raise ValueError(f"日志 {log.log_id} 的提交人不在当日人员快照")
            logs_by_person[log.person_id].append(log)

        # (person, department) -> 评价人。每条日志只属于一个部门。
        expected: dict[tuple[str, str], str] = {}
        for person in organization.persons:
            if not person.active:
                continue
            if ":" in person.person_id:
                raise ValueError(f"人员编号不能包含冒号：{person.person_id}")
            if not any(item.role in self.roles for item in person.membership_list()):
                continue
            for membership in person.membership_list():
                if membership.role not in self.roles:
                    continue
                if not membership.department_id:
                    raise ValueError(f"人员 {person.person_id} 缺少部门")
                leader = people.get(membership.leader_id or "")
                expected_role = self.roles[membership.role]
                if (
                    not leader
                    or not leader.active
                    or leader.person_id == person.person_id
                ):
                    raise ValueError(f"人员 {person.person_id} 缺少有效直属评价人")
                leader_membership = organization.membership(
                    leader.person_id,
                    membership.department_id,
                )
                if leader_membership is None or leader_membership.role != expected_role:
                    raise ValueError(f"人员 {person.person_id} 缺少有效直属评价人")
                expected[(person.person_id, membership.department_id)] = leader.person_id

        units: dict[str, LogEvaluationState] = {}
        ai_evaluations: dict[str, AiEvaluationState] = {}
        submitted_departments: dict[str, set[str]] = defaultdict(set)
        for person in organization.persons:
            person_logs = logs_by_person.get(person.person_id, [])
            for log in person_logs:
                department_id = log.department_id or person.department_id or ""
                evaluator_id = expected.get((person.person_id, department_id))
                if evaluator_id is None:
                    continue
                submitted_departments[person.person_id].add(department_id)
                key = unit_key(log.log_id, evaluator_id)
                units[key] = LogEvaluationState(
                    log_id=log.log_id,
                    person_id=person.person_id,
                    evaluator_id=evaluator_id,
                    department_ids=[department_id] if department_id else [],
                )
                ai_evaluations[log.log_id] = AiEvaluationState(log_id=log.log_id)

        # 应交名单覆盖所有有评价人的人，没交的人也要出现在缺交统计里。
        eligible = {person_id for person_id, _ in expected}
        submission_status = {}
        for person in organization.persons:
            person_id = person.person_id
            if person_id not in eligible:
                continue
            person_logs = logs_by_person.get(person_id, [])
            submission_status[person_id] = SubmissionStatus(
                person_id=person_id,
                submitted=bool(person_logs),
                log_id=person_logs[-1].log_id if person_logs else None,
                log_ids=sorted(log.log_id for log in person_logs),
                department_ids=sorted(submitted_departments.get(person_id, set())),
            )

        evaluators: dict[str, EvaluatorProgress] = {}
        for unit in units.values():
            progress = evaluators.setdefault(
                unit.evaluator_id,
                EvaluatorProgress(evaluator_id=unit.evaluator_id),
            )
            key = unit_key(unit.log_id, unit.evaluator_id)
            if key not in progress.unit_keys:
                progress.unit_keys.append(key)
            if unit.log_id not in progress.log_ids:
                progress.log_ids.append(unit.log_id)
        for progress in evaluators.values():
            progress.unit_keys.sort()
            progress.log_ids.sort()

        return DailySnapshot(
            workflow_run_id=workflow_run_id,
            target_date=target_date,
            organization=organization,
            logs=logs,
            submission_status=submission_status,
            ai_evaluations=ai_evaluations,
            evaluation_units=units,
            evaluators=evaluators,
            created_at=now,
            updated_at=now,
        )
