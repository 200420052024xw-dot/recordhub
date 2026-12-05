"""Appointment journal (MySQL) and the dispatcher that executes due plans."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from recordhub.external.persistence.mysql_organization import MySqlConnection
from recordhub.internal.kernel import AppointmentPlan


Handler = Callable[[str, dict[str, object]], None]


class AppointmentJournal:
    def __init__(self, connection: MySqlConnection) -> None:
        self.connection = connection

    def book(self, plan: AppointmentPlan) -> None:
        self.connection.execute(
            """
            INSERT INTO appointments
                (`key`, action, payload, due_at, expires_at, lane, status, attempts, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, 'pending', 0, %s)
            ON DUPLICATE KEY UPDATE
                payload=VALUES(payload),
                due_at=VALUES(due_at),
                expires_at=VALUES(expires_at),
                lane=VALUES(lane),
                status='pending',
                updated_at=VALUES(updated_at)
            """,
            (
                plan.key,
                plan.action,
                json.dumps(plan.payload, ensure_ascii=False),
                plan.due_at.isoformat(),
                plan.expires_at.isoformat() if plan.expires_at else None,
                plan.lane,
                datetime.now(UTC).isoformat(),
            ),
        )

    def due(self, now: datetime) -> list[dict[str, Any]]:
        return self.connection.query(
            "SELECT * FROM appointments WHERE status='pending' AND due_at <= %s "
            "ORDER BY due_at",
            (now.isoformat(),),
        )

    def mark(self, key: str, status: str, *, error: str | None = None) -> None:
        self.connection.execute(
            "UPDATE appointments SET status=%s, attempts=attempts+1, last_error=%s, "
            "updated_at=%s WHERE `key`=%s",
            (status, error, datetime.now(UTC).isoformat(), key),
        )

    def retry(self, key: str, due_at: datetime) -> None:
        self.connection.execute(
            "UPDATE appointments SET status='pending', due_at=%s, updated_at=%s "
            "WHERE `key`=%s",
            (due_at.isoformat(), datetime.now(UTC).isoformat(), key),
        )

    def cleanup(self, retention_days: int) -> int:
        cutoff = datetime.now(UTC) - timedelta(days=retention_days)
        return self.connection.execute(
            "DELETE FROM appointments WHERE status='done' AND updated_at <= %s",
            (cutoff.isoformat(),),
        )


class AppointmentDispatcher:
    def __init__(
        self,
        journal: AppointmentJournal,
        handler: Handler,
        *,
        retry_minutes: int = 60,
        retry_limit: int = 3,
    ) -> None:
        self.journal = journal
        self.handler = handler
        self.retry_minutes = retry_minutes
        self.retry_limit = retry_limit

    def dispatch(self) -> None:
        now = datetime.now(UTC)
        for row in self.journal.due(now):
            expires_at = row["expires_at"]
            if expires_at and datetime.fromisoformat(expires_at) <= now:
                self.journal.mark(row["key"], "expired")
                continue
            payload = json.loads(row["payload"])
            try:
                self.handler(row["action"], payload)
            except Exception as exc:
                attempts = int(row["attempts"]) + 1
                if attempts <= self.retry_limit:
                    self.journal.retry(
                        row["key"],
                        now + timedelta(minutes=self.retry_minutes),
                    )
                else:
                    self.journal.mark(row["key"], "failed", error=str(exc))
            else:
                self.journal.mark(row["key"], "done")
