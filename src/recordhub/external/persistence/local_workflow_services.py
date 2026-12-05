from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from recordhub.external.persistence.file_state import FileStateStore
from recordhub.external.persistence.mysql_submissions import MySqlSubmissionInbox
from recordhub.external.persistence.mysql_worklog_reviews import MySqlWorklogReviews
from recordhub.external.persistence.roster import FileRosterArchive
from recordhub.internal.notification.models import DeliveryContext, DeliveryResult, NotificationRequest
from recordhub.internal.prompt.models import PromptSelection
from recordhub.internal.worklog import DailySnapshot
from recordhub.internal.worklog.snapshot import SnapshotBuilder


class BuiltinPrompts:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def builtin(self, prompt_code: str) -> str:
        return (self.directory / f"{prompt_code}.txt").read_text(encoding="utf-8")

    def resolve(self, prompt_code: str, user_id: str) -> PromptSelection | None:
        return None


class PausedNotifications:
    def send(self, request: NotificationRequest, context: DeliveryContext) -> DeliveryResult:
        return DeliveryResult(key=request.key, status="suppressed", reason="企业微信通知尚未接入")


class LocalSnapshots:
    def __init__(
        self, state: FileStateStore, roster: FileRosterArchive,
        logs: MySqlSubmissionInbox, reviews: MySqlWorklogReviews,
    ) -> None:
        self.state = state
        self.roster = roster
        self.logs = logs
        self.reviews = reviews

    @staticmethod
    def _days(start: date, end: date):
        return (start + timedelta(days=offset) for offset in range((end - start).days + 1))

    def snapshots(self, start: date, end: date) -> dict[date, DailySnapshot]:
        snapshots = {}
        for day in self._days(start, end):
            snapshot = self.state.load_check_snapshot(day)
            if snapshot is None and (organization := self.roster.load_organization(day)) is not None:
                logs, _ = self.logs.logs_for_date(day, organization)
                snapshot = SnapshotBuilder().build(
                    workflow_run_id=f"mysql:{day}", target_date=day, organization=organization,
                    logs=logs, now=datetime.now(timezone.utc),
                )
                self.reviews.restore_evaluations(snapshot)
            if snapshot is not None:
                snapshots[day] = snapshot
        return snapshots

    def versions(self, start: date, end: date) -> tuple[tuple[date, str | None], ...]:
        result = []
        for day in self._days(start, end):
            snapshot = self.state.load_check_snapshot(day)
            version = snapshot.updated_at.isoformat() if snapshot else "mysql" if self.roster.exists(day) else None
            result.append((day, version))
        return tuple(result)
