"""Appointment journal (MySQL) and the dispatcher that executes due plans."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from recordhub.external.clock import SystemClock
from recordhub.external.persistence.mysql_organization import MySqlConnection
from recordhub.internal.kernel import AppointmentPlan, Clock

logger = logging.getLogger(__name__)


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
        """到期按时间先后比，不按字符串比：due_at 是 VARCHAR，存的是带时区的 ISO 串。"""
        rows = self.connection.query("SELECT * FROM appointments WHERE status='pending'")
        moments = {row["key"]: datetime.fromisoformat(row["due_at"]) for row in rows}
        return sorted(
            (row for row in rows if moments[row["key"]] <= now),
            key=lambda row: moments[row["key"]],
        )

    def mark(self, key: str, status: str, *, error: str | None = None) -> None:
        self.connection.execute(
            "UPDATE appointments SET status=%s, attempts=attempts+1, last_error=%s, "
            "updated_at=%s WHERE `key`=%s",
            (status, error, datetime.now(UTC).isoformat(), key),
        )

    def retry(self, key: str, due_at: datetime) -> None:
        # 这次失败要计入 attempts，否则 retry_limit 永远数不到，任务会无限重试。
        self.connection.execute(
            "UPDATE appointments SET status='pending', due_at=%s, attempts=attempts+1, "
            "updated_at=%s WHERE `key`=%s",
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
        clock: Clock | None = None,
    ) -> None:
        self.journal = journal
        self.handler = handler
        self.retry_minutes = retry_minutes
        self.retry_limit = retry_limit
        self.clock = clock or SystemClock()

    def dispatch(self) -> None:
        now = self.clock.now()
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
                # 派发失败必须留痕，否则线上只能靠查调度表才知道出过错。
                logger.error(
                    "调度任务执行失败 action=%s key=%s attempts=%s error=%s",
                    row["action"], row["key"], attempts, exc,
                    exc_info=True,
                )
                if attempts <= self.retry_limit:
                    self.journal.retry(
                        row["key"],
                        now + timedelta(minutes=self.retry_minutes),
                    )
                else:
                    self.journal.mark(row["key"], "failed", error=str(exc))
            else:
                self.journal.mark(row["key"], "done")
