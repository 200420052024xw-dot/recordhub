"""MySQL persistence for submitted work logs."""

from __future__ import annotations

from datetime import date, timezone

from recordhub.external.persistence.mysql_organization import MySqlConnection
from recordhub.internal.organization import Organization
from recordhub.internal.worklog import DailySnapshot, WorkLog, WorkLogSubmission
from recordhub.internal.worklog.final_evaluation import render_final_evaluation
from recordhub.internal.worklog.models import submission_key


class MySqlSubmissionInbox:
    def __init__(self, connection: MySqlConnection) -> None:
        self.connection = connection

    def save(self, submission: WorkLogSubmission) -> None:
        self.save_many([submission])

    def save_many(self, submissions: list[WorkLogSubmission]) -> None:
        if any(not row.department_id for row in submissions):
            raise ValueError("正式日志必须指定所属部门")
        with self.connection.transaction() as db, db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO worklog_submission (submission_id, person_id, target_date, "
                "department_id, submitted_at, created_at, progress, difficulties, reflection, other_text) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS incoming "
                "ON DUPLICATE KEY UPDATE progress=incoming.progress, difficulties=incoming.difficulties, "
                "reflection=incoming.reflection, other_text=incoming.other_text, submitted_at=incoming.submitted_at",
                [
                    (row.submission_id, row.person_id, row.target_date, row.department_id,
                     row.submitted_at.astimezone(timezone.utc).replace(tzinfo=None),
                     row.submitted_at.astimezone(timezone.utc).replace(tzinfo=None),
                     row.progress, row.difficulties, row.reflection, row.other)
                    for row in submissions
                ],
            )

    def _rows(self, start: date, end: date) -> list[dict]:
        return self.connection.query(
            "SELECT s.*, p.name, COALESCE(m.role,p.org_office,'') AS role, "
            "d.name AS department_name FROM worklog_submission s "
            "JOIN org_person p ON p.person_id=s.person_id "
            "JOIN org_department d ON d.department_id=s.department_id "
            "LEFT JOIN org_membership m ON m.person_id=s.person_id AND m.department_id=s.department_id "
            "WHERE s.target_date BETWEEN %s AND %s ORDER BY s.target_date,s.submitted_at,s.submission_id",
            (start, end),
        )

    def pending(self, target_date: date) -> dict[str, WorkLogSubmission]:
        result: dict[str, WorkLogSubmission] = {}
        for row in self._rows(target_date, target_date):
            item = WorkLogSubmission(
                submission_id=row["submission_id"], person_id=row["person_id"],
                name=row["name"], role=row["role"], department_name=row["department_name"],
                department_id=row["department_id"], target_date=row["target_date"],
                submitted_at=row["submitted_at"].replace(tzinfo=timezone.utc),
                progress=row["progress"], difficulties=row["difficulties"],
                reflection=row["reflection"], other=row["other_text"],
            )
            result[submission_key(item)] = item
        return result

    def discard(self, submission: WorkLogSubmission) -> None:
        # These are formal records. The legacy staging flush does not use this store.
        return None

    def logs_in_window(
        self, start: date, end: date, organization: Organization,
    ) -> tuple[list[WorkLog], dict[str, str]]:
        return [
            WorkLog(
                log_id=row["submission_id"], person_id=row["person_id"],
                department_id=row["department_id"],
                submitted_at=row["submitted_at"].replace(tzinfo=timezone.utc),
                progress=row["progress"], difficulties=row["difficulties"],
                reflection=row["reflection"], other=row["other_text"],
                full_log=WorkLog.compose(
                    row["progress"], row["difficulties"], row["reflection"], row["other_text"],
                ),
            )
            for row in self._rows(start, end)
        ], {}

    def logs_for_date(
        self, target_date: date, organization: Organization,
    ) -> tuple[list[WorkLog], dict[str, str]]:
        return self.logs_in_window(target_date, target_date, organization)

    def backfill_full_logs(self, logs: list[WorkLog]) -> None:
        # The full text is composed from the four stored fields.
        return None

    def write_final_evaluations(self, snapshot: DailySnapshot) -> tuple[dict[str, str], dict[str, str]]:
        return {log.log_id: render_final_evaluation(snapshot, log.log_id) for log in snapshot.logs}, {}