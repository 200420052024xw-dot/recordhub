from __future__ import annotations

from datetime import date, datetime
from typing import Callable, Protocol

from recordhub.internal.organization import Organization
from recordhub.internal.worklog.models import (
    CloudObject,
    DailySnapshot,
    SubmissionWriteResult,
    WorkLog,
    WorkLogRun,
    WorkLogSubmission,
)
from recordhub.internal.worklog.reporting import DocumentSpec
from recordhub.internal.worklog.rules import HumanEvaluationChoice


class WorkLogStateStore(Protocol):
    def get_or_create_run(self, target_date: date) -> WorkLogRun: ...

    def load_run(self, target_date: date) -> WorkLogRun | None: ...

    def list_incomplete_runs(self) -> list[WorkLogRun]: ...

    def set_status(
        self,
        target_date: date,
        status: str,
        *,
        error: str | None = None,
    ) -> WorkLogRun: ...

    def save_snapshot(self, snapshot: DailySnapshot) -> None: ...

    def load_snapshot(self, target_date: date) -> DailySnapshot | None: ...

    def load_check_snapshot(self, target_date: date) -> DailySnapshot | None: ...

    def update_snapshot(
        self,
        target_date: date,
        mutate: Callable[[DailySnapshot], object],
    ) -> bool: ...

    def list_stale_incomplete(self, stale_days: int) -> list[WorkLogRun]: ...

    def cleanup_completed(self, retention_days: int) -> int: ...

    def purge_stale_incomplete(self, stale_days: int) -> list[dict[str, object]]: ...


class WorkLogRepository(Protocol):
    def logs_for_date(
        self,
        target_date: date,
        organization: Organization,
    ) -> tuple[list[WorkLog], dict[str, str]]: ...

    def logs_in_window(
        self,
        start: date,
        end: date,
        organization: Organization,
    ) -> tuple[list[WorkLog], dict[str, str]]: ...

    def backfill_full_logs(self, logs: list[WorkLog]) -> None: ...

    def write_final_evaluations(
        self,
        snapshot: DailySnapshot,
    ) -> tuple[dict[str, str], dict[str, str]]: ...


class EvaluationStore(Protocol):
    def publish_ai(
        self,
        snapshot: DailySnapshot,
    ) -> tuple[dict[str, tuple[str, str]], dict[str, str]]: ...

    def human_candidates(
        self,
        snapshot: DailySnapshot,
    ) -> tuple[list[tuple[str, HumanEvaluationChoice]], dict[str, str]]: ...


class RosterArchive(Protocol):
    def exists(self, target_date: date) -> bool: ...

    def save(self, snapshot: DailySnapshot) -> None: ...

    def load_organization(self, target_date: date) -> Organization | None: ...


class DocumentPublisher(Protocol):
    def publish(
        self,
        specs: list[DocumentSpec],
        existing: dict[str, CloudObject],
    ) -> tuple[dict[str, CloudObject], dict[str, str]]: ...


class ReportIndexStore(Protocol):
    def publish(
        self,
        snapshot: DailySnapshot,
        objects: dict[str, CloudObject],
    ) -> dict[str, str]: ...


class SubmissionStatisticsStore(Protocol):
    def publish(
        self,
        target_date: date,
        organization: Organization,
        logs: list[WorkLog],
    ) -> dict[str, object]: ...

    def issues(self, target_date: date) -> dict[str, str]: ...


class WorkLogSubmissionGateway(Protocol):
    def pending(self, target_date: date) -> dict[str, WorkLogSubmission]: ...

    def flush(self, target_date: date) -> tuple[int, dict[str, str]]: ...


class SubmissionInbox(Protocol):
    def save(self, submission: WorkLogSubmission) -> None: ...
    def save_many(self, submissions: list[WorkLogSubmission]) -> None: ...

    def pending(self, target_date: date) -> dict[str, WorkLogSubmission]:
        """以 submission_key() 为键：同一人不同部门的提交各自独立。"""
        ...

    def discard(self, submission: WorkLogSubmission) -> None: ...


class SubmissionWriter(Protocol):
    def write(
        self,
        target_date: date,
        submissions: dict[str, WorkLogSubmission],
        organization: Organization,
    ) -> SubmissionWriteResult: ...


class AutomationReminderStore(Protocol):
    def pending(self, person_id: str) -> bool: ...

    def acknowledge(self, person_id: str, now: datetime) -> None: ...
