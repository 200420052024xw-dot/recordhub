from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from recordhub.internal.periodic_analysis.models import (
    ConfirmationRecord,
    CycleRun,
    ReportConfirmation,
    ReportDraft,
)
from recordhub.internal.worklog import DailySnapshot


class PeriodicAnalysisStateStore(Protocol):
    def save(self, run: CycleRun) -> None: ...

    def load(self, run_id: str) -> CycleRun | None: ...

    def all_runs(self) -> list[CycleRun]: ...

    def pending(self) -> list[CycleRun]: ...


class AnalysisMaterialSource(Protocol):
    def snapshots(self, start: date, end: date) -> dict[date, DailySnapshot]: ...

    def versions(self, start: date, end: date) -> tuple[tuple[date, str | None], ...]: ...


class AnalysisResultStore(Protocol):
    def require(self, kind: str) -> None: ...

    def publish_department(
        self,
        run: CycleRun,
        department_id: str,
        texts: dict[str, str],
    ) -> str | None: ...

    def publish_team(self, run: CycleRun, code: str, content: dict[str, object]) -> str | None: ...

    def confirmation(
        self,
        run: CycleRun,
        department_id: str,
    ) -> ConfirmationRecord | None: ...

    def publish_report(
        self,
        run: CycleRun,
        code: str,
        title: str,
        url: str,
    ) -> None: ...


class AnalysisDocumentPublisher(Protocol):
    def publish(
        self,
        run: CycleRun,
        code: str,
        title: str,
        markdown: str,
    ) -> str: ...


class ReportDraftStore(Protocol):
    def pending_drafts(self, kind: str) -> list[ReportDraft]: ...


class ReportConfirmationStore(Protocol):
    def supports(self, kind: str) -> bool: ...

    def upsert(self, write: ReportConfirmation, *, cutoff: datetime) -> bool: ...
