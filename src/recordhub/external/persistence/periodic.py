from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from recordhub.external.persistence.file_state import FileStateStore, utc_now
from recordhub.internal.periodic_analysis import CycleRun


class FilePeriodicAnalysisStateStore:
    def __init__(self, state_dir: str | Path) -> None:
        FileStateStore(state_dir)
        self.root = Path(state_dir) / "periodic_analysis"

    def _path(self, run_id: str) -> Path:
        return self.root / f"{run_id}.json"

    def save(self, run: CycleRun) -> None:
        run.updated_at = utc_now()
        FileStateStore.write_json(
            self._path(run.run_id),
            run.model_dump(mode="json"),
        )

    def load(self, run_id: str) -> CycleRun | None:
        path = self._path(run_id)
        if not path.exists():
            return None
        return CycleRun.model_validate(FileStateStore.read_json(path))

    def all_runs(self) -> list[CycleRun]:
        if not self.root.is_dir():
            return []
        return [
            CycleRun.model_validate(FileStateStore.read_json(path))
            for path in sorted(self.root.glob("*.json"))
        ]

    def pending(self) -> list[CycleRun]:
        return [run for run in self.all_runs() if run.status != "COMPLETED"]

    def cleanup_completed(self, retention_days: int = 2) -> int:
        cutoff = utc_now() - timedelta(days=retention_days)
        removed = 0
        for run in self.all_runs():
            if run.status == "COMPLETED" and (run.completed_at or run.updated_at) <= cutoff:
                self._path(run.run_id).unlink(missing_ok=True)
                removed += 1
        return removed

    def activation(self, today: date) -> date:
        path = self.root.parent / "periodic_activation.json"
        if path.exists():
            return date.fromisoformat(FileStateStore.read_json(path)["activation_date"])
        FileStateStore.write_json(
            path,
            {"schema_version": 1, "activation_date": today.isoformat()},
        )
        return today
