from __future__ import annotations

from recordhub.internal.kernel import StrictModel
from recordhub.internal.periodic_analysis.periods import AnalysisSchedule


class PeriodicAnalysisPolicy(StrictModel):
    schedules: dict[str, AnalysisSchedule]
    confirmation_time: str
    retry_interval_minutes: int = 60
    retry_limit: int = 3
