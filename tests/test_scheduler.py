from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from recordhub.external.scheduler.appointments import (
    AppointmentDispatcher,
    AppointmentJournal,
)
from recordhub.internal.kernel import AppointmentPlan


class FakeConnection:
    """内存版预约簿：验证分发语义，不需要真实数据库。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def execute(self, sql: str, params=()) -> int:
        statement = " ".join(sql.split())
        if statement.startswith("INSERT INTO appointments"):
            key, action, payload, due_at, expires_at, lane, updated_at = params
            self.rows[key] = {
                "key": key,
                "action": action,
                "payload": payload,
                "due_at": due_at,
                "expires_at": expires_at,
                "lane": lane,
                "status": "pending",
                "attempts": 0,
                "last_error": None,
                "updated_at": updated_at,
            }
            return 1
        if statement.startswith("UPDATE appointments SET status=%s"):
            status, error, updated_at, key = params
            row = self.rows[key]
            row.update(status=status, last_error=error, updated_at=updated_at)
            row["attempts"] += 1
            return 1
        if statement.startswith("UPDATE appointments SET status='pending'"):
            due_at, updated_at, key = params
            self.rows[key].update(status="pending", due_at=due_at, updated_at=updated_at)
            return 1
        return 0

    def query(self, sql: str, params=()) -> list[dict]:
        now = params[0]
        return [
            row
            for row in self.rows.values()
            if row["status"] == "pending" and row["due_at"] <= now
        ]


class SchedulerTests(unittest.TestCase):
    def test_due_appointment_is_dispatched_once(self):
        calls = []
        journal = AppointmentJournal(FakeConnection())
        journal.book(
            AppointmentPlan(
                key="worklog.generate:2026-11-10",
                action="worklog.generate",
                payload={"target_date": "2026-11-10"},
                due_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
        )
        dispatcher = AppointmentDispatcher(
            journal,
            lambda action, payload: calls.append((action, payload)),
        )
        dispatcher.dispatch()
        dispatcher.dispatch()
        self.assertEqual(calls, [("worklog.generate", {"target_date": "2026-11-10"})])


if __name__ == "__main__":
    unittest.main()
