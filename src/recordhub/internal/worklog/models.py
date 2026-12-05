from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field, field_validator, model_validator

from recordhub.internal.kernel import StrictModel
from recordhub.internal.organization import Organization


class WorkflowStatus(StrEnum):
    INITIALIZING = "INITIALIZING"
    SNAPSHOT_BUILDING = "SNAPSHOT_BUILDING"
    SNAPSHOT_READY = "SNAPSHOT_READY"
    LOGS_RUNNING = "LOGS_RUNNING"
    WAITING_EVALUATIONS = "WAITING_EVALUATIONS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class UnitStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_CONFIRMATION = "WAITING_CONFIRMATION"
    CONFIRMED = "CONFIRMED"
    FAILED = "FAILED"


class LogResource(StrictModel):
    resource_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: Literal["课程", "技术"]
    description: str = ""

    @field_validator("resource_id", "name", "description", mode="before")
    @classmethod
    def clean_text(cls, value):
        return value.strip() if isinstance(value, str) else value


class WorkLog(StrictModel):
    log_id: str
    source_record_id: str | None = None
    submitted_at: datetime
    person_id: str
    # 这份日志属于哪个部门。跨部门的人每个部门一条，内容可以相同。
    department_id: str | None = None
    progress: str = ""
    difficulties: str = ""
    reflection: str = ""
    other: str = ""
    full_log: str = ""
    final_evaluation: str = ""
    achievement_refs: list[str] = Field(default_factory=list)
    resources: list[LogResource] = Field(default_factory=list)

    @staticmethod
    def compose(
        progress: str,
        difficulties: str,
        reflection: str,
        other: str,
        full_log: str = "",
    ) -> str:
        if not any((progress, difficulties, reflection, other)):
            return full_log.strip()
        return "\n".join(
            f"{label}:{value.strip() or '未填写'}"
            for label, value in (
                ("工作进展", progress),
                ("工作困难", difficulties),
                ("心得反思", reflection),
                ("其他", other),
            )
        )

    def content(self) -> str:
        return self.compose(
            self.progress,
            self.difficulties,
            self.reflection,
            self.other,
            self.full_log,
        )


class SubmissionStatus(StrictModel):
    person_id: str
    submitted: bool
    log_id: str | None = None
    log_ids: list[str] = Field(default_factory=list)
    # 已交日志覆盖的部门；缺交按部门判定。
    department_ids: list[str] = Field(default_factory=list)


class FinalEvaluation(StrictModel):
    person_id: str
    log_id: str
    evaluator_id: str
    positive: str
    improvement: str
    source: Literal["AI", "HUMAN"] = "AI"


class CloudObject(StrictModel):
    business_key: str
    token: str
    url: str
    folder_token: str | None = None
    content_written: bool = False


class WorkLogRun(StrictModel):
    workflow_run_id: str
    workflow_type: str = "worklog"
    target_date: date
    status: str
    current_stage: str
    started_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    retry_count: int = 0
    last_error: str | None = None


class LogPromptInput(StrictModel):
    target_date: date
    person_id: str
    log_id: str
    log: str


class LogPromptOutput(StrictModel):
    positive: str
    improvement: str

    @model_validator(mode="after")
    def nonempty(self) -> "LogPromptOutput":
        if not self.positive.strip() or not self.improvement.strip():
            raise ValueError("逐日志评价的肯定和改进内容都不能为空")
        return self


class AiEvaluationState(StrictModel):
    log_id: str
    status: UnitStatus = UnitStatus.PENDING
    positive_ai: str | None = None
    improvement_ai: str | None = None
    record_id: str | None = None
    evaluation_id: str | None = None
    evaluated_at: datetime | None = None
    ai_evaluated_at: datetime | None = None
    prompt_source: Literal["TABLE", "BUILTIN"] | None = None
    prompt_record_id: str | None = None
    error: str | None = None
    retry_count: int = 0
    retry_after: datetime | None = None
    fallback: str = ""


class LogEvaluationState(StrictModel):
    log_id: str
    person_id: str
    evaluator_id: str
    department_ids: list[str] = Field(default_factory=list)
    status: UnitStatus = UnitStatus.PENDING
    positive_ai: str | None = None
    improvement_ai: str | None = None
    positive_final: str | None = None
    improvement_final: str | None = None
    source: Literal["AI", "HUMAN"] = "AI"
    manual_skipped: bool = False
    record_id: str | None = None
    evaluation_id: str | None = None
    evaluated_at: datetime | None = None
    ai_evaluated_at: datetime | None = None
    prompt_source: Literal["TABLE", "BUILTIN"] | None = None
    prompt_record_id: str | None = None
    confirmed_at: datetime | None = None
    error: str | None = None
    retry_count: int = 0
    retry_after: datetime | None = None
    fallback: str = ""


class EvaluatorProgress(StrictModel):
    evaluator_id: str
    log_ids: list[str] = Field(default_factory=list)
    unit_keys: list[str] = Field(default_factory=list)
    notified: bool = False
    closed: bool = False


class DailySnapshot(StrictModel):
    schema_version: int = 1
    workflow_run_id: str
    target_date: date
    organization: Organization
    logs: list[WorkLog]
    submission_status: dict[str, SubmissionStatus]
    ai_evaluations: dict[str, AiEvaluationState] = Field(default_factory=dict)
    evaluation_units: dict[str, LogEvaluationState] = Field(default_factory=dict)
    evaluators: dict[str, EvaluatorProgress] = Field(default_factory=dict)
    final_evaluations: dict[str, str] = Field(default_factory=dict)
    final_evaluations_written_at: dict[str, datetime] = Field(default_factory=dict)
    cloud_objects: dict[str, CloudObject] = Field(default_factory=dict)
    evaluations_published: bool = False
    issues: dict[str, str] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class WorkLogSubmission(StrictModel):
    schema_version: int = 1
    submission_id: str
    person_id: str
    name: str
    role: str
    department_name: str = ""
    # None 表示「交一份」，写回时按该人全部任职部门扇出成多条日志。
    department_id: str | None = None
    submitted_at: datetime
    target_date: date
    progress: str = ""
    difficulties: str = ""
    reflection: str = ""
    other: str = ""


def submission_key(submission: WorkLogSubmission) -> str:
    """暂存键：同一人同一天，合并提交与分部门提交互不覆盖。"""
    return f"{submission.person_id}:{submission.department_id or ''}"


class SubmissionWriteResult(StrictModel):
    # 暂存键（人 + 部门），见 submission_key()。
    written_keys: tuple[str, ...] = ()
    issues: dict[str, str] = Field(default_factory=dict)
