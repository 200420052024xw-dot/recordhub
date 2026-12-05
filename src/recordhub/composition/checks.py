from __future__ import annotations

from recordhub.composition.schedules import ScheduleConfig
from recordhub.composition.settings import AppSettings


def check_configuration(
    settings: AppSettings,
    schedules: ScheduleConfig,
) -> tuple[dict[str, object], int]:
    missing = settings.missing_variables()
    ready = not missing
    return (
        {
            "status": "ready" if ready else "incomplete",
            "missing_variables": missing,
            "warnings": ["云文档汇报和旧通知已暂停"],
            "timezone": schedules.timezone,
            "state_dir": settings.state_dir,
            "scheduler_enabled": settings.scheduler_enabled,
            "periodic_analysis_enabled": settings.workflow2_enabled,
        },
        0 if ready else 1,
    )
