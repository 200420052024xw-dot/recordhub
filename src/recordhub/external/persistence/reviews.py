from __future__ import annotations

from datetime import date
from pathlib import Path

from recordhub.external.persistence.file_state import FileStateStore


def _safe(value: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in "-_") else "_" for ch in value)


class FileReviewInbox:
    def __init__(self, state_dir: str | Path) -> None:
        FileStateStore(state_dir)
        self.root = Path(state_dir) / "reviews"

    def _path(self, kind: str, reviewer_name: str) -> Path:
        return self.root / kind / f"{_safe(reviewer_name)}.json"

    def record(
        self,
        kind: str,
        reviewer_name: str,
        *,
        reviewer_id: str,
        target_date: date,
        item_id: str,
        payload: dict[str, object],
    ) -> None:
        path = self._path(kind, reviewer_name)
        document = (
            FileStateStore.read_json(path)
            if path.exists()
            else {
                "schema_version": 1,
                "kind": kind,
                "reviewer_id": reviewer_id,
                "reviewer_name": reviewer_name,
                "target_date": target_date.isoformat(),
                "items": {},
            }
        )
        if document.get("target_date") != target_date.isoformat():
            document["items"] = {}
            document["target_date"] = target_date.isoformat()
        document["reviewer_id"] = reviewer_id
        document["reviewer_name"] = reviewer_name
        document["items"][item_id] = payload
        FileStateStore.write_json(path, document)

    def documents(self, kind: str) -> list[dict[str, object]]:
        directory = self.root / kind
        if not directory.is_dir():
            return []
        return [FileStateStore.read_json(path) for path in sorted(directory.glob("*.json"))]

    def discard(self, kind: str, reviewer_name: str) -> None:
        self._path(kind, reviewer_name).unlink(missing_ok=True)
