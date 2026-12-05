from __future__ import annotations

from datetime import date
from pathlib import Path

from recordhub.external.persistence.file_state import FileStateStore
from recordhub.internal.worklog import WorkLogSubmission
from recordhub.internal.worklog.models import submission_key


def _safe(value: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in value)


class FileSubmissionInbox:
    def __init__(self, state_dir: str | Path) -> None:
        FileStateStore(state_dir)
        self.root = Path(state_dir) / "workbuddy" / "submissions"

    def _path(self, name: str) -> Path:
        return self.root / f"{_safe(name)}.json"

    def save(self, submission: WorkLogSubmission) -> None:
        FileStateStore.write_json(
            self._path(submission_key(submission)),
            submission.model_dump(mode="json"),
        )

    def pending(self, target_date: date) -> dict[str, WorkLogSubmission]:
        if not self.root.is_dir():
            return {}
        latest: dict[str, WorkLogSubmission] = {}
        for path in sorted(self.root.glob("*.json")):
            try:
                submission = WorkLogSubmission.model_validate(FileStateStore.read_json(path))
            except (OSError, ValueError) as exc:
                raise ValueError(f"提交缓存文件损坏：{path}") from exc
            if submission.target_date == target_date:
                latest[submission_key(submission)] = submission
        return latest

    def discard(self, submission: WorkLogSubmission) -> None:
        self._path(submission_key(submission)).unlink(missing_ok=True)


class FileAutomationReminderStore:
    def __init__(self, state_dir: str | Path) -> None:
        FileStateStore(state_dir)
        self.path = Path(state_dir) / "workbuddy" / "automation.json"

    def _read(self) -> dict[str, dict[str, str]]:
        if not self.path.exists():
            return {}
        try:
            payload = FileStateStore.read_json(self.path)
        except (OSError, ValueError):
            return {}
        return payload.get("persons", {}) if isinstance(payload, dict) else {}

    def pending(self, person_id: str) -> bool:
        state = self._read().get(person_id)
        return state is None or not state.get("acknowledged_at")

    def acknowledge(self, person_id: str, now) -> None:
        persons = self._read()
        record = persons.setdefault(person_id, {})
        record.setdefault("first_reminded_at", now.isoformat())
        record["acknowledged_at"] = now.isoformat()
        FileStateStore.write_json(
            self.path,
            {"schema_version": 1, "persons": persons},
        )
