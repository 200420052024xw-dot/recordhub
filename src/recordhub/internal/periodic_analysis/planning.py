from __future__ import annotations

from datetime import date, datetime, time

from recordhub.internal.kernel import SHANGHAI, AppointmentPlan
from recordhub.internal.periodic_analysis.periods import due
from recordhub.internal.periodic_analysis.policy import PeriodicAnalysisPolicy


def _moment(day: date, clock: str) -> datetime:
    hour, minute = (int(value) for value in clock.split(":", 1))
    return datetime.combine(day, time(hour, minute), SHANGHAI)


def plan_periodic_day(
    scheduled_day: date,
    policy: PeriodicAnalysisPolicy,
    *,
    activation_date: date | None = None,
) -> list[AppointmentPlan]:
    plans: list[AppointmentPlan] = []
    for kind, schedule in policy.schedules.items():
        eligible = due(schedule, scheduled_day)
        if kind == "stage" and activation_date is not None:
            first = date.fromordinal(
                activation_date.toordinal()
                + int(schedule.options.get("startup_wait_complete_days", 0))
                + 1
            )
            eligible = (
                schedule.enabled
                and scheduled_day >= first
                and (scheduled_day - first).days
                % int(schedule.options.get("every_days", 1))
                == 0
            )
        if not eligible:
            continue
        run_at = str(schedule.options.get("run_at", "04:00"))
        plans.append(
            AppointmentPlan(
                key=f"periodic.generate:{kind}:{scheduled_day}",
                action="periodic.generate",
                payload={"kind": kind, "scheduled_date": scheduled_day.isoformat()},
                due_at=_moment(scheduled_day, run_at),
                lane="ai",
            )
        )
    return plans
