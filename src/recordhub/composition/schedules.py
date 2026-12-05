"""Load and validate editable workflow schedules."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_TIME_PATTERN = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_SCHEDULE_TYPES = {"daily", "weekly", "monthly", "interval_days"}
_WEEKDAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}


@dataclass(frozen=True, slots=True)
class WorkflowSchedule:
    name: str
    enabled: bool
    schedule_type: str
    time: str
    depends_on: tuple[str, ...] = ()
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ScheduleConfig:
    timezone: str
    workflows: dict[str, WorkflowSchedule]


def load_schedule_config(
    path: str | Path = "config/schedules.toml",
) -> ScheduleConfig:
    config_path = Path(path)
    if not config_path.exists():
        raise ValueError(f"Schedule configuration does not exist: {config_path}")
    # Editors on Windows may prepend a UTF-8 BOM, which tomllib rejects.
    # utf-8-sig accepts UTF-8 with or without that leading signature.
    try:
        raw = tomllib.loads(config_path.read_text(encoding="utf-8-sig"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(
            f"Invalid schedule configuration {config_path}: {exc}"
        ) from exc
    timezone = str(raw.get("timezone", ""))
    # Windows may not ship an IANA timezone database. RecordHub's required
    # timezone is therefore accepted explicitly; other zones still use the
    # platform database when available.
    if timezone != "Asia/Shanghai":
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown schedule timezone: {timezone}") from exc

    raw_workflows = raw.get("workflows")
    if not isinstance(raw_workflows, dict) or not raw_workflows:
        raise ValueError("Schedule configuration must contain [workflows.*] entries")
    workflows: dict[str, WorkflowSchedule] = {}
    for name, values in raw_workflows.items():
        if not isinstance(values, dict):
            raise ValueError(f"Workflow schedule {name} must be a table")
        schedule_type = str(values.get("schedule_type", ""))
        run_time = str(values.get("time", ""))
        if schedule_type not in _SCHEDULE_TYPES:
            raise ValueError(f"Workflow schedule {name} has invalid schedule_type")
        if not _TIME_PATTERN.fullmatch(run_time):
            raise ValueError(f"Workflow schedule {name} has invalid time: {run_time}")
        _validate_type_options(name, schedule_type, values)
        depends_on = tuple(str(item) for item in values.get("depends_on", []))
        options = {
            key: value
            for key, value in values.items()
            if key not in {"enabled", "schedule_type", "time", "depends_on"}
        }
        workflows[name] = WorkflowSchedule(
            name=name,
            enabled=bool(values.get("enabled", True)),
            schedule_type=schedule_type,
            time=run_time,
            depends_on=depends_on,
            options=options,
        )
    for workflow in workflows.values():
        unknown = [
            dependency
            for dependency in workflow.depends_on
            if dependency not in workflows
        ]
        if unknown:
            raise ValueError(
                f"Workflow schedule {workflow.name} has unknown dependencies: "
                f"{', '.join(unknown)}"
            )
    _check_dependency_cycles(workflows)
    return ScheduleConfig(timezone=timezone, workflows=workflows)


def _validate_type_options(name: str, schedule_type: str, values: dict[str, Any]) -> None:
    if "report_notify_at" in values and not _TIME_PATTERN.fullmatch(str(values["report_notify_at"])):
        raise ValueError(f"Workflow schedule {name} has invalid report_notify_at")
    if "report_notify_days" in values:
        days = values["report_notify_days"]
        if not isinstance(days, int) or isinstance(days, bool) or days < 0:
            raise ValueError(f"Workflow schedule {name} needs nonnegative report_notify_days")
    if "analysis_date_offset_days" in values:
        offset = values["analysis_date_offset_days"]
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError(f"Workflow schedule {name} needs nonnegative analysis_date_offset_days")
    if "notify_at" in values and not _TIME_PATTERN.fullmatch(str(values["notify_at"])):
        raise ValueError(f"Workflow schedule {name} has invalid notify_at")
    if "auto_advance_at" in values:
        deadline = str(values["auto_advance_at"])
        if deadline and not _TIME_PATTERN.fullmatch(deadline):
            raise ValueError(f"Workflow schedule {name} has invalid auto_advance_at")
    if "confirmation_days" in values:
        days = values["confirmation_days"]
        if not isinstance(days, int) or days < 0:
            raise ValueError(f"Workflow schedule {name} needs nonnegative confirmation_days")
    if "confirmation_time" in values and not _TIME_PATTERN.fullmatch(str(values["confirmation_time"])):
        raise ValueError(f"Workflow schedule {name} has invalid confirmation_time")
    for key in ("submit_opens_at", "submit_closes_at"):
        if key in values and not _TIME_PATTERN.fullmatch(str(values[key])):
            raise ValueError(f"Workflow schedule {name} has invalid {key}")
    if "submit_opens_at" in values and "submit_closes_at" in values:
        if str(values["submit_opens_at"]) >= str(values["submit_closes_at"]):
            raise ValueError(
                f"Workflow schedule {name} needs submit_opens_at earlier than "
                "submit_closes_at")
    if "opens_at" in values:
        opens = str(values["opens_at"])
        if not _TIME_PATTERN.fullmatch(opens):
            raise ValueError(f"Workflow schedule {name} has invalid opens_at")
        if opens >= str(values.get("time", "")):
            raise ValueError(
                f"Workflow schedule {name} needs opens_at earlier than time")
    if schedule_type == "weekly" and values.get("weekday") not in _WEEKDAYS:
        raise ValueError(f"Weekly task {name} needs weekday mon..sun")
    if schedule_type == "monthly":
        day = values.get("day")
        if not isinstance(day, int) or not 1 <= day <= 28:
            raise ValueError(f"Monthly task {name} needs day between 1 and 28")
    if schedule_type == "interval_days":
        every_days = values.get("every_days")
        if not isinstance(every_days, int) or every_days < 1:
            raise ValueError(f"Interval task {name} needs positive every_days")
        if "startup_wait_complete_days" in values:
            wait_days = values["startup_wait_complete_days"]
            material_days = values.get("material_days", 3)
            if (not isinstance(wait_days, int) or not isinstance(material_days, int)
                    or wait_days < material_days or material_days < 1):
                raise ValueError(f"Interval task {name} must wait for its complete material days")
        try:
            date.fromisoformat(str(values.get("anchor_date", "")))
        except ValueError as exc:
            raise ValueError(f"Interval task {name} needs ISO anchor_date") from exc


def _check_dependency_cycles(workflows: dict[str, WorkflowSchedule]) -> None:
    visited: set[str] = set()
    active: set[str] = set()

    def visit(name: str) -> None:
        if name in active:
            raise ValueError(f"Schedule dependency cycle detected at {name}")
        if name in visited:
            return
        active.add(name)
        for dependency in workflows[name].depends_on:
            visit(dependency)
        active.remove(name)
        visited.add(name)

    for workflow_name in workflows:
        visit(workflow_name)
