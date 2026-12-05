from __future__ import annotations

from recordhub.internal.kernel import StrictModel


class WorkLogPolicy(StrictModel):
    run_at: str = "01:00"
    material_days_ago: int = 1
    review_merge_at: str = "21:40"
    statistics_scheduled: bool = True
    auto_advance_at: str = ""
    notify_at: str = "08:00"
    report_notify_at: str = "22:00"
    llm_retry_interval_minutes: int = 60
    llm_retry_limit: int = 3
    batch_limit: int = 50
