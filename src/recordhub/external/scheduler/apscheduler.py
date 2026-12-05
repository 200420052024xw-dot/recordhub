from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from recordhub.external.scheduler.appointments import AppointmentDispatcher
from recordhub.internal.kernel import AppointmentPlan


class SchedulerAdapter:
    def __init__(
        self,
        *,
        journal,
        timezone: str,
        planner: Callable[[date], list[AppointmentPlan]],
        handler: Callable[[str, dict[str, object]], None],
    ) -> None:
        self.dispatcher = AppointmentDispatcher(journal, handler)
        self.planner = planner
        self.timezone = ZoneInfo(timezone)
        self.scheduler = BackgroundScheduler(timezone=timezone)

    def start(self) -> None:
        self.scheduler.add_job(
            self.plan_day,
            "cron",
            hour=0,
            minute=0,
            id="plan_day",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        self.scheduler.add_job(
            self.dispatcher.dispatch,
            "interval",
            minutes=1,
            id="dispatch",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        self.scheduler.start()

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)

    def plan_day(self, day: date | None = None) -> None:
        target = day or datetime.now(self.timezone).date()
        for plan in self.planner(target):
            self.journal.book(plan)
