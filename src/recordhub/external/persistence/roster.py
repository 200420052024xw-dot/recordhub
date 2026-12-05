from __future__ import annotations

from datetime import date
from pathlib import Path

from recordhub.external.persistence.file_state import FileStateStore
from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.worklog import DailySnapshot


class FileRosterArchive:
    def __init__(self, state_dir: str | Path) -> None:
        FileStateStore(state_dir)
        self.root = Path(state_dir) / "rosters"

    def _path(self, target_date: date) -> Path:
        return self.root / f"{target_date.isoformat()}.json"

    def exists(self, target_date: date) -> bool:
        return self._path(target_date).exists()

    def save(self, snapshot: DailySnapshot) -> None:
        organization = snapshot.organization
        FileStateStore.write_json(
            self._path(snapshot.target_date),
            {
                "schema_version": 1,
                "target_date": snapshot.target_date.isoformat(),
                "organization": organization.model_dump(mode="json"),
            },
        )

    def load_organization(self, target_date: date) -> Organization | None:
        path = self._path(target_date)
        if not path.exists():
            return None
        try:
            payload = FileStateStore.read_json(path)
            return Organization.model_validate(payload["organization"])
        except (OSError, ValueError, KeyError):
            return None
