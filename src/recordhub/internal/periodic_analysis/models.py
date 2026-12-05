from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field

from recordhub.internal.kernel import StrictModel
from recordhub.internal.periodic_analysis.skills import SkillInput


class MaterialStatistics(StrictModel):
    expected_people: int = 0
    submitted_people: int = 0
    missing_people: int = 0
    expected_person_days: int = 0
    submitted_person_days: int = 0
    missing_person_days: int = 0


class PreparedMaterial(StrictModel):
    input: SkillInput
    statistics: MaterialStatistics | None


class DepartmentResult(StrictModel):
    department_id: str
    minister_id: str
    drafts: dict[str, dict[str, Any]] = Field(default_factory=dict)
    draft_text: dict[str, str] = Field(default_factory=dict)
    final_text: dict[str, str] = Field(default_factory=dict)
    unconfirmed: list[str] = Field(default_factory=list)
    confirmation_record_id: str | None = None
    analysis_published: bool = False


class CycleRun(StrictModel):
    schema_version: int = 1
    run_id: str
    kind: Literal["stage", "monthly", "weekly"]
    scheduled_date: date
    start_date: date
    end_date: date
    review_deadline_at: datetime | None = None
    status: Literal[
        "PENDING",
        "WAITING_CONFIRMATION",
        "BLOCKED",
        "FAILED",
        "COMPLETED",
    ] = "PENDING"
    retry_count: int = 0
    retry_after: datetime | None = None
    departments: dict[str, DepartmentResult] = Field(default_factory=dict)
    team_results: dict[str, dict[str, Any]] = Field(default_factory=dict)
    weekly_reference: dict[str, dict[str, Any]] = Field(default_factory=dict)
    department_results: dict[str, dict[str, dict[str, Any]]] = Field(default_factory=dict)
    document_tokens: dict[str, str] = Field(default_factory=dict)
    document_urls: dict[str, str] = Field(default_factory=dict)
    notification_ids: dict[str, str] = Field(default_factory=dict)
    issues: dict[str, str] = Field(default_factory=dict)
    last_error: str | None = None
    frozen_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class DepartmentAnalysis(StrictModel):
    department_name: str
    items: list[dict[str, Any]] = Field(default_factory=list)


class WeeklySummaryInput(StrictModel):
    skill_code: str
    start_date: date
    end_date: date
    reference_items: list[dict[str, Any]] = Field(default_factory=list)
    departments: list[DepartmentAnalysis] = Field(default_factory=list)


class ReportSection(StrictModel):
    label: str
    text: str


class ReportDraft(StrictModel):
    task_id: str
    date: date
    name: str
    owner_id: str
    sections: tuple[ReportSection, ...]


class ReportConfirmation(StrictModel):
    kind: Literal["stage", "monthly"]
    task_id: str
    accept: bool
    edited: dict[str, str] = Field(default_factory=dict)
    received_at: datetime | None = None


class ConfirmationRecord(StrictModel):
    record_id: str
    submitted_at: datetime | None = None
    decisions: dict[str, str] = Field(default_factory=dict)
    edited: dict[str, str] = Field(default_factory=dict)
