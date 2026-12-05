from __future__ import annotations

from datetime import date, datetime, time, timedelta

from recordhub.internal.kernel import SHANGHAI, AppointmentPlan
from recordhub.internal.worklog.policy import WorkLogPolicy


def _moment(day: date, clock: str) -> datetime:
    hour, minute = (int(value) for value in clock.split(":", 1))
    return datetime.combine(day, time(hour, minute), SHANGHAI)


def plan_worklog_day(scheduled_day: date, policy: WorkLogPolicy) -> list[AppointmentPlan]:
    target = scheduled_day - timedelta(days=policy.material_days_ago)
    payload = {"target_date": target.isoformat()}
    end = _moment(scheduled_day + timedelta(days=1), "00:00")
    cutoff = _moment(scheduled_day, policy.auto_advance_at) if policy.auto_advance_at else None
    plans: list[AppointmentPlan] = []
    if policy.statistics_scheduled:
        plans.append(
            AppointmentPlan(
                key=f"worklog.statistics:{target}",
                action="worklog.statistics",
                payload=payload,
                due_at=_moment(scheduled_day, policy.statistics_at or policy.run_at),
                expires_at=end,
            )
        )
    if policy.morning_report_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.morning_report:{target}",
                action="worklog.minister_report",
                payload=payload,
                due_at=_moment(scheduled_day, policy.morning_report_at),
                expires_at=end,
            )
        )
    if policy.remind_unsubmitted_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.remind:{scheduled_day}:t2200",
                action="worklog.remind_unsubmitted",
                payload={"target_date": scheduled_day.isoformat(), "kind": "t2200"},
                due_at=_moment(scheduled_day, policy.remind_unsubmitted_at),
                expires_at=end,
            )
        )
    if policy.remind_unsubmitted_final_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.remind:{scheduled_day}:t2300",
                action="worklog.remind_unsubmitted",
                payload={"target_date": scheduled_day.isoformat(), "kind": "t2300"},
                due_at=_moment(scheduled_day, policy.remind_unsubmitted_final_at),
                expires_at=end,
            )
        )
    if policy.minister_remind_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.minister_remind:{target}:early",
                action="worklog.minister_remind",
                payload=dict(payload, final=False),
                due_at=_moment(scheduled_day, policy.minister_remind_at),
                expires_at=end,
            )
        )
    if policy.minister_remind_final_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.minister_remind:{target}:final",
                action="worklog.minister_remind",
                payload=dict(payload, final=True),
                due_at=_moment(scheduled_day, policy.minister_remind_final_at),
                expires_at=end,
            )
        )
    plans.append(
        AppointmentPlan(
            key=f"worklog.generate:{target}",
            action="worklog.generate",
            payload=payload,
            due_at=_moment(scheduled_day, policy.run_at),
            lane="ai",
            expires_at=cutoff or end,
        )
    )
    if policy.notify_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.review:{target}",
                action="worklog.review",
                payload=payload,
                due_at=_moment(scheduled_day, policy.notify_at),
                expires_at=cutoff or end,
            )
        )
    if policy.finalize_chain_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.finalize:{target}",
                action="worklog.finalize_day",
                payload=payload,
                due_at=_moment(scheduled_day, policy.finalize_chain_at),
                expires_at=cutoff or end,
            )
        )
    if policy.report_notify_at:
        plans.append(
            AppointmentPlan(
                key=f"worklog.send:{target}",
                action="worklog.send",
                payload=payload,
                due_at=_moment(scheduled_day, policy.report_notify_at),
                expires_at=end,
            )
        )
    return plans
