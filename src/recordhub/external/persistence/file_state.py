from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from recordhub.external.persistence.errors import WorkflowStateError
from recordhub.internal.worklog import DailySnapshot, WorkLogRun


T = TypeVar("T")

LEGACY_MARKERS = (
    "workflow1",
    "workflow2",
    "checked/workflow1",
    "checked/workflow2",
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class FileStateStore:
    """Single-process JSON state with atomic replacement and no legacy migration."""

    schema_version = 1

    def __init__(
        self,
        root: str | Path,
        *,
        workflow_type: str = "worklog",
        snapshot_model: type[Any] = DailySnapshot,
    ) -> None:
        self.root = Path(root)
        self.workflow_type = workflow_type
        self.snapshot_model = snapshot_model
        self.runs_dir = self.root / workflow_type
        self.checked_dir = self.root / "checked" / workflow_type
        self._lock = threading.RLock()
        self._reject_legacy_state()

    def _reject_legacy_state(self) -> None:
        if not self.root.exists():
            return
        found = [marker for marker in LEGACY_MARKERS if (self.root / marker).exists()]
        delivery = self.root / "notification_delivery.json"
        if delivery.exists():
            try:
                document = json.loads(delivery.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                document = {}
            if document.get("schema_version") != 1:
                found.append("notification_delivery.json")
        if found:
            raise WorkflowStateError(
                "检测到旧版状态目录，请为新部署配置新的空 RECORDHUB_STATE_DIR："
                + ", ".join(found)
            )

    def _path(self, target_date: date) -> Path:
        return self.runs_dir / f"{target_date.isoformat()}.json"

    def _checked_path(self, target_date: date) -> Path:
        return self.checked_dir / f"{target_date.isoformat()}.json"

    @staticmethod
    def _empty_document() -> dict[str, Any]:
        return {
            "schema_version": FileStateStore.schema_version,
            "run": None,
            "snapshot": None,
            "external_records": {},
            "notifications": {},
            "cache": {},
        }

    def _read(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return self._empty_document()
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkflowStateError(f"状态文件损坏：{path}") from exc
        if document.get("schema_version") != self.schema_version:
            raise WorkflowStateError(f"不支持的状态版本：{path}")
        return {**self._empty_document(), **document}

    @staticmethod
    def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def _write(self, target_date: date, document: dict[str, Any]) -> None:
        self._atomic_write(self._path(target_date), document)

    def _mutate(
        self,
        target_date: date,
        mutate: Callable[[dict[str, Any]], T],
    ) -> T:
        with self._lock:
            document = self._read(self._path(target_date))
            result = mutate(document)
            self._write(target_date, document)
            return result

    def get_or_create_run(self, target_date: date) -> WorkLogRun:
        def mutate(document: dict[str, Any]) -> WorkLogRun:
            if document["run"] is not None:
                return WorkLogRun.model_validate(document["run"])
            now = utc_now()
            run = WorkLogRun(
                workflow_run_id=str(uuid4()),
                target_date=target_date,
                status="INITIALIZING",
                current_stage="initializing",
                started_at=now,
                updated_at=now,
            )
            document["run"] = run.model_dump(mode="json")
            return run

        return self._mutate(target_date, mutate)

    def get_or_create_workflow(self, target_date: date) -> WorkLogRun:
        return self.get_or_create_run(target_date)

    def load_run(self, target_date: date) -> WorkLogRun | None:
        raw = self._read(self._path(target_date))["run"]
        return WorkLogRun.model_validate(raw) if raw is not None else None

    def load_workflow(self, target_date: date) -> WorkLogRun | None:
        return self.load_run(target_date)

    def list_incomplete_runs(self) -> list[WorkLogRun]:
        return [run for run in self._all_runs() if run.status != "COMPLETED"]

    def list_incomplete_workflows(self) -> list[WorkLogRun]:
        return self.list_incomplete_runs()

    def _all_runs(self) -> list[WorkLogRun]:
        if not self.runs_dir.exists():
            return []
        runs: list[WorkLogRun] = []
        for path in sorted(self.runs_dir.glob("*.json")):
            raw = self._read(path)["run"]
            if raw is not None:
                runs.append(WorkLogRun.model_validate(raw))
        return runs

    def list_stale_incomplete(
        self,
        stale_days: int,
        *,
        today: date | None = None,
    ) -> list[WorkLogRun]:
        cutoff = (today or utc_now().date()) - timedelta(days=stale_days)
        return [run for run in self.list_incomplete_runs() if run.target_date < cutoff]

    def set_status(
        self,
        target_date: date,
        status: str,
        *,
        error: str | None = None,
    ) -> WorkLogRun:
        def mutate(document: dict[str, Any]) -> WorkLogRun:
            run = (
                WorkLogRun.model_validate(document["run"])
                if document["run"] is not None
                else self.get_or_create_run(target_date)
            )
            run.status = status
            run.current_stage = status.lower()
            run.updated_at = utc_now()
            run.last_error = error
            if status == "COMPLETED":
                run.completed_at = run.updated_at
            document["run"] = run.model_dump(mode="json")
            return run

        return self._mutate(target_date, mutate)

    def save_snapshot(self, snapshot: DailySnapshot) -> None:
        def mutate(document: dict[str, Any]) -> None:
            document["snapshot"] = snapshot.model_dump(mode="json")

        self._mutate(snapshot.target_date, mutate)

    def _snapshot_from(self, path: Path) -> DailySnapshot | None:
        raw = self._read(path)["snapshot"]
        return self.snapshot_model.model_validate(raw) if raw is not None else None

    def load_snapshot(self, target_date: date) -> DailySnapshot | None:
        return self._snapshot_from(self._path(target_date))

    def load_check_snapshot(self, target_date: date) -> DailySnapshot | None:
        checked = self._checked_path(target_date)
        if checked.exists():
            return self._snapshot_from(checked)
        return self.load_snapshot(target_date)

    def update_snapshot(
        self,
        target_date: date,
        mutate: Callable[[DailySnapshot], object],
    ) -> bool:
        def apply(document: dict[str, Any]) -> bool:
            if document["snapshot"] is None:
                raise WorkflowStateError(f"{target_date} 缺少快照")
            snapshot = self.snapshot_model.model_validate(document["snapshot"])
            result = mutate(snapshot)
            snapshot.updated_at = utc_now()
            document["snapshot"] = snapshot.model_dump(mode="json")
            return result is not False

        return self._mutate(target_date, apply)

    def get_external_record(self, target_date: date, key: str) -> dict[str, str] | None:
        value = self._read(self._path(target_date))["external_records"].get(key)
        return dict(value) if isinstance(value, dict) else None

    def map_external_record(
        self,
        target_date: date,
        key: str,
        table_name: str,
        record_id: str,
    ) -> None:
        def mutate(document: dict[str, Any]) -> None:
            document["external_records"][key] = {
                "table_name": table_name,
                "record_id": record_id,
            }

        self._mutate(target_date, mutate)

    def notification_sent(self, target_date: date, key: str) -> bool:
        return self._read(self._path(target_date))["notifications"].get(key, {}).get(
            "status"
        ) == "sent"

    def reserve_notification(self, target_date: date, key: str) -> bool:
        def mutate(document: dict[str, Any]) -> bool:
            current = document["notifications"].get(key)
            if current and current.get("status") in {"reserved", "sent"}:
                return False
            document["notifications"][key] = {"status": "reserved", "updated_at": utc_now().isoformat()}
            return True

        return self._mutate(target_date, mutate)

    def release_notification(self, target_date: date, key: str) -> None:
        def mutate(document: dict[str, Any]) -> None:
            document["notifications"].pop(key, None)

        self._mutate(target_date, mutate)

    def complete_notification(self, target_date: date, key: str, message_id: str) -> None:
        def mutate(document: dict[str, Any]) -> None:
            document["notifications"][key] = {
                "status": "sent",
                "message_id": message_id,
                "updated_at": utc_now().isoformat(),
            }

        self._mutate(target_date, mutate)

    def save_cache(self, key: str, payload: Any) -> None:
        path = self.root / "cache" / f"{key}.json"
        self._atomic_write(path, {"schema_version": 1, "value": payload})

    def load_cache(self, key: str) -> Any | None:
        path = self.root / "cache" / f"{key}.json"
        if not path.exists():
            return None
        return self._read(path).get("value")

    def cleanup_completed(
        self,
        retention_days: int,
        *,
        today: date | None = None,
    ) -> int:
        cutoff = (today or utc_now().date()) - timedelta(days=retention_days)
        removed = 0
        for run in self._all_runs():
            if run.status == "COMPLETED" and run.target_date < cutoff:
                self._path(run.target_date).unlink(missing_ok=True)
                self._checked_path(run.target_date).unlink(missing_ok=True)
                removed += 1
        return removed

    def purge_stale_incomplete(
        self,
        stale_days: int,
        *,
        today: date | None = None,
    ) -> list[dict[str, object]]:
        purged: list[dict[str, object]] = []
        for run in self.list_stale_incomplete(stale_days, today=today):
            document = self._read(self._path(run.target_date))
            self._path(run.target_date).unlink(missing_ok=True)
            purged.append(
                {
                    "target_date": run.target_date.isoformat(),
                    "status": run.status,
                    "external_records": len(document["external_records"]),
                    "notifications": len(document["notifications"]),
                    "last_error": run.last_error,
                }
            )
        return purged

    @staticmethod
    def read_json(path: str | Path) -> dict[str, Any]:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    @staticmethod
    def write_json(path: str | Path, payload: dict[str, Any]) -> None:
        FileStateStore._atomic_write(Path(path), payload)
