"""MySQL persistence for daily submission statistics snapshots.

worklog_submission_stats 表按 (stat_date, department_id, snapshot_kind) 记录
每天三个时点（22:00 / 23:00 / final）的部门提交情况，供晨报与审计使用。
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from recordhub.external.persistence.mysql_organization import MySqlConnection
from recordhub.internal.organization import Organization
from recordhub.internal.worklog import WorkLog
from recordhub.internal.worklog.submission import submittable_departments


class MySqlSubmissionStats:
    def __init__(self, connection: MySqlConnection) -> None:
        self.connection = connection

    def publish(
        self,
        target_date: date,
        organization: Organization,
        logs: list[WorkLog],
        *,
        kind: str = "final",
    ) -> dict[str, object]:
        rows = self._compute(target_date, organization, logs)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self.connection.transaction() as db, db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO worklog_submission_stats "
                "(stat_date, department_id, expected, submitted, missing_ids, snapshot_kind, captured_at) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) AS incoming "
                "ON DUPLICATE KEY UPDATE expected=incoming.expected, submitted=incoming.submitted, "
                "missing_ids=incoming.missing_ids, captured_at=incoming.captured_at",
                [
                    (target_date, row["department_id"], row["expected"], row["submitted"],
                     row["missing_ids"], kind, now)
                    for row in rows
                ],
            )
        return {
            "target_date": target_date.isoformat(),
            "kind": kind,
            "written": len(rows),
            "issues": {},
            "status": "ok",
        }

    def issues(self, target_date: date) -> dict[str, str]:
        return {}

    def final(self, target_date: date) -> dict[str, dict]:
        """定版快照：department_id -> 行数据；没有则空表。"""
        rows = self.connection.query(
            "SELECT department_id, expected, submitted, missing_ids, captured_at "
            "FROM worklog_submission_stats WHERE stat_date=%s AND snapshot_kind='final'",
            (target_date,),
        )
        return {row["department_id"]: dict(row) for row in rows}

    def _compute(
        self, target_date: date, organization: Organization, logs: list[WorkLog],
    ) -> list[dict]:
        submitted_by_dept: dict[str, set[str]] = {}
        for log in logs:
            if not log.department_id:
                continue
            submitted_by_dept.setdefault(log.department_id, set()).add(log.person_id)
        rows = []
        for department in organization.departments:
            # 应交口径与提醒一致：只算在该部门担任基层或骨干的在职成员。
            expected = [
                person.person_id
                for person, _membership in organization.members_in_department(department.department_id)
                if department.department_id in submittable_departments(person, organization)
            ]
            done = sorted(set(expected) & submitted_by_dept.get(department.department_id, set()))
            missing = [pid for pid in expected if pid not in set(done)]
            rows.append({
                "department_id": department.department_id,
                "expected": len(expected),
                "submitted": len(done),
                "missing_ids": ",".join(missing),
            })
        return rows
