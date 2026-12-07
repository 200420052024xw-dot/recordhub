from __future__ import annotations

import unittest
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from recordhub.external.scheduler.appointments import (
    AppointmentDispatcher,
    AppointmentJournal,
)
from recordhub.external.scheduler.apscheduler import SchedulerAdapter
from recordhub.internal.kernel import SHANGHAI, AppointmentPlan
from recordhub.internal.worklog.planning import plan_worklog_day
from recordhub.internal.worklog.policy import WorkLogPolicy

UTC = timezone.utc
# 与 schedules.toml 的 workflow1_daily 一致。
DAILY_POLICY = WorkLogPolicy(
    run_at="01:00",
    statistics_at="00:10",
    auto_advance_at="22:30",
    finalize_chain_at="22:35",
    notify_at="08:00",
    report_notify_at="",
    remind_unsubmitted_at="22:00",
    remind_unsubmitted_final_at="23:00",
    minister_remind_at="22:00",
    minister_remind_final_at="22:20",
)


class FakeConnection:
    """内存版预约簿：验证分发语义，不需要真实数据库。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def execute(self, sql: str, params=()) -> int:
        statement = " ".join(sql.split())
        if statement.startswith("INSERT INTO appointments"):
            key, action, payload, due_at, expires_at, lane, updated_at = params
            # 与 MySQL 的 ON DUPLICATE KEY UPDATE 一致：已存在的行只改这几列，attempts 保留。
            row = self.rows.setdefault(key, {"attempts": 0, "last_error": None})
            row.update(
                key=key, action=action, payload=payload, due_at=due_at, expires_at=expires_at,
                lane=lane, status="pending", updated_at=updated_at,
            )
            return 1
        if statement.startswith("UPDATE appointments SET status=%s"):
            status, error, updated_at, key = params
            row = self.rows[key]
            row.update(status=status, last_error=error, updated_at=updated_at)
            row["attempts"] += 1
            return 1
        if statement.startswith("UPDATE appointments SET status='pending'"):
            due_at, updated_at, key = params
            row = self.rows[key]
            row.update(status="pending", due_at=due_at, updated_at=updated_at)
            if "attempts=attempts+1" in statement:
                row["attempts"] += 1
            return 1
        return 0

    def query(self, sql: str, params=()) -> list[dict]:
        rows = [row for row in self.rows.values() if row["status"] == "pending"]
        if "due_at <=" in sql:
            # due_at 列是 VARCHAR：MySQL 按字符串比较，替身照搬这个行为。
            rows = [row for row in rows if row["due_at"] <= params[0]]
        return sorted(rows, key=lambda row: row["due_at"])


class RecordingScheduler:
    """APScheduler 的替身：只记录注册的作业，不起后台线程。"""

    def __init__(self) -> None:
        self.jobs: list[tuple] = []
        self.started = False

    def add_job(self, func, trigger, **options) -> None:
        self.jobs.append((func, trigger, options))

    def start(self) -> None:
        self.started = True


class MutableClock:
    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def now(self) -> datetime:
        return self.moment


def generate_plan(day: date) -> AppointmentPlan:
    return AppointmentPlan(
        key=f"worklog.generate:{day}",
        action="worklog.generate",
        payload={"target_date": day.isoformat()},
        due_at=datetime.combine(day, time(1), SHANGHAI),
    )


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


class SchedulerAdapterTests(unittest.TestCase):
    def build(self, connection: FakeConnection) -> SchedulerAdapter:
        adapter = SchedulerAdapter(
            journal=AppointmentJournal(connection),
            timezone="Asia/Shanghai",
            planner=lambda day: [generate_plan(day)],
            handler=lambda action, payload: None,
        )
        adapter.scheduler = RecordingScheduler()
        return adapter

    def test_plan_day_books_every_plan(self):
        connection = FakeConnection()
        self.build(connection).plan_day(date(2026, 12, 8))
        self.assertEqual(["worklog.generate:2026-12-08"], list(connection.rows))

    def test_start_books_todays_plan(self):
        """白天上线或重启时当天的预约也得登记：只在 0 点登记一次的话，错过就整天不跑。"""
        connection = FakeConnection()
        adapter = self.build(connection)
        adapter.start()
        today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        self.assertEqual([f"worklog.generate:{today}"], list(connection.rows))
        self.assertEqual({"plan_day", "dispatch"}, {job[2]["id"] for job in adapter.scheduler.jobs})

    def test_start_still_runs_when_todays_booking_fails(self):
        # 补排失败不能挡着网站启动；0 点的例行登记还会再试一次。
        def broken_planner(day):
            raise RuntimeError("database unavailable")

        adapter = SchedulerAdapter(
            journal=AppointmentJournal(FakeConnection()),
            timezone="Asia/Shanghai",
            planner=broken_planner,
            handler=lambda action, payload: None,
        )
        adapter.scheduler = RecordingScheduler()
        with self.assertLogs("recordhub.external.scheduler.apscheduler", level="ERROR"):
            adapter.start()
        self.assertTrue(adapter.scheduler.started)
        self.assertEqual({"plan_day", "dispatch"}, {job[2]["id"] for job in adapter.scheduler.jobs})


class AppointmentDueTests(unittest.TestCase):
    def test_due_is_compared_as_instants_not_strings(self):
        # 08:00（上海）就是 00:00 UTC；due_at 列是 VARCHAR，按字符串比会晚 8 小时才到期。
        journal = AppointmentJournal(FakeConnection())
        journal.book(
            AppointmentPlan(
                key="worklog.review:2026-12-07",
                action="worklog.review",
                payload={},
                due_at=datetime(2026, 12, 8, 8, 0, tzinfo=SHANGHAI),
            )
        )
        self.assertEqual(1, len(journal.due(datetime(2026, 12, 8, 0, 5, tzinfo=UTC))))
        self.assertEqual(0, len(journal.due(datetime(2026, 12, 7, 23, 59, tzinfo=UTC))))


class AppointmentRetryTests(unittest.TestCase):
    def test_failing_appointment_is_logged(self):
        # 派发失败必须留下日志：否则线上只能靠查调度表才知道出过错。
        clock = MutableClock(datetime(2026, 12, 8, 0, 0, tzinfo=UTC))
        connection = FakeConnection()
        journal = AppointmentJournal(connection)
        journal.book(
            AppointmentPlan(
                key="periodic.generate:stage:2026-12-08",
                action="periodic.generate",
                payload={},
                due_at=clock.now() - timedelta(minutes=1),
            )
        )

        def failing(action, payload):
            raise RuntimeError("boom")

        dispatcher = AppointmentDispatcher(journal, failing, clock=clock)
        with self.assertLogs("recordhub.external.scheduler.appointments", level="ERROR") as captured:
            dispatcher.dispatch()
        self.assertTrue(any("periodic.generate" in line for line in captured.output))
        self.assertTrue(any("boom" in line for line in captured.output))

    def test_failing_appointment_stops_after_the_retry_limit(self):
        # 没有过期时间的任务一旦永久失败，不能每小时无限重试下去。
        clock = MutableClock(datetime(2026, 12, 8, 0, 0, tzinfo=UTC))
        connection = FakeConnection()
        journal = AppointmentJournal(connection)
        journal.book(
            AppointmentPlan(
                key="periodic.generate:stage:2026-12-08",
                action="periodic.generate",
                payload={},
                due_at=clock.now() - timedelta(minutes=1),
            )
        )
        calls = []

        def failing(action, payload):
            calls.append(clock.now())
            raise RuntimeError("boom")

        dispatcher = AppointmentDispatcher(journal, failing, clock=clock)
        for _ in range(8):
            dispatcher.dispatch()
            clock.moment += timedelta(hours=1)
        self.assertEqual(4, len(calls))  # 首次 + 3 次重试
        self.assertEqual("failed", connection.rows["periodic.generate:stage:2026-12-08"]["status"])


class WorklogDayTimelineTests(unittest.TestCase):
    def test_a_day_of_appointments_runs_at_their_local_times(self):
        day = date(2026, 12, 8)
        journal = AppointmentJournal(FakeConnection())
        for plan in plan_worklog_day(day, DAILY_POLICY):
            journal.book(plan)
        # SystemClock 返回 UTC 时刻，这里照搬：上海 00:00 = 前一天 16:00 UTC。
        midnight = datetime(2026, 12, 7, 16, 0, tzinfo=UTC)
        clock = MutableClock(midnight)
        fired = []
        dispatcher = AppointmentDispatcher(
            journal,
            lambda action, payload: fired.append((clock.now(), action, payload)),
            clock=clock,
        )
        for minute in range(24 * 60):
            clock.moment = midnight + timedelta(minutes=minute)
            dispatcher.dispatch()

        def local(entry):
            moment, action, payload = entry
            return moment.astimezone(SHANGHAI).strftime("%H:%M"), action, payload

        self.assertEqual(
            sorted([
                ("00:10", "worklog.statistics", {"target_date": "2026-12-07"}),
                ("01:00", "worklog.generate", {"target_date": "2026-12-07"}),
                ("08:00", "worklog.review", {"target_date": "2026-12-07"}),
                ("22:00", "worklog.remind_unsubmitted",
                 {"target_date": "2026-12-08", "kind": "t2200"}),
                ("22:00", "worklog.minister_remind",
                 {"target_date": "2026-12-07", "final": False}),
                ("22:20", "worklog.minister_remind",
                 {"target_date": "2026-12-07", "final": True}),
                ("22:35", "worklog.finalize_day", {"target_date": "2026-12-07"}),
                ("23:00", "worklog.remind_unsubmitted",
                 {"target_date": "2026-12-08", "kind": "t2300"}),
            ]),
            sorted(local(entry) for entry in fired),
        )


if __name__ == "__main__":
    unittest.main()
