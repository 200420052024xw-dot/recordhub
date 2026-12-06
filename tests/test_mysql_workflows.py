from datetime import date, datetime, timezone
from unittest import TestCase
from unittest.mock import MagicMock

from recordhub.external.persistence.mysql_submissions import MySqlSubmissionInbox
from recordhub.internal.worklog import WorkLog, WorkLogSubmission


class MySqlFormalLogTests(TestCase):
    def test_two_departments_use_one_transaction_without_replacing_log_ids(self):
        connection = MagicMock()
        cursor = connection.transaction.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        base = WorkLogSubmission(
            submission_id="first", person_id="P1", name="Student", role="基层学生",
            department_name="A", department_id="A", progress="progress",
            submitted_at=datetime(2026, 12, 5, tzinfo=timezone.utc),
            target_date=date(2026, 12, 5),
        )
        MySqlSubmissionInbox(connection).save_many([
            base, base.model_copy(update={"submission_id": "second", "department_id": "B"}),
        ])
        connection.transaction.assert_called_once()
        sql, values = cursor.executemany.call_args.args
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        self.assertNotIn("submission_id=", sql.partition("ON DUPLICATE KEY UPDATE")[2])
        self.assertEqual(len(values), 2)
        self.assertNotEqual(values[0][0], values[1][0])


class MySqlSubmissionStatsTests(TestCase):
    def test_publish_upserts_department_rows_with_comma_separated_missing(self):
        from recordhub.external.persistence.mysql_submission_stats import MySqlSubmissionStats
        from recordhub.internal.organization import Department, Organization, Person

        connection = MagicMock()
        cursor = connection.transaction.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        organization = Organization(
            persons=[
                Person(person_id="P1", name="甲", role="基层学生", department_id="D1"),
                Person(person_id="P2", name="乙", role="基层学生", department_id="D1"),
                # 部长不算应交：应交口径与提醒一致（只算基层/骨干）。
                Person(person_id="M1", name="部长", role="部长", department_id="D1"),
            ],
            departments=[Department(department_id="D1", name="D1部门", minister_id="M1")],
        )
        logs = [WorkLog(log_id="l1", person_id="P1", department_id="D1",
                        submitted_at=datetime(2026, 12, 4, tzinfo=timezone.utc),
                        progress="p", difficulties="d", reflection="r", other="o")]
        result = MySqlSubmissionStats(connection).publish(
            date(2026, 12, 4), organization, logs, kind="t2200",
        )
        self.assertEqual("ok", result["status"])
        sql, values = cursor.executemany.call_args.args
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        row = values[0]
        self.assertEqual(("2026-12-04", "D1", 2, 1, "P2", "t2200"),
                         (str(row[0]), row[1], row[2], row[3], row[4], row[5]))
