from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from recordhub.external.persistence.errors import WorkflowStateError
from recordhub.external.persistence.file_state import FileStateStore
from recordhub.internal.organization import Organization
from recordhub.internal.worklog import DailySnapshot


class FileStateStoreTests(unittest.TestCase):
    def test_run_and_snapshot_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            store = FileStateStore(root)
            run = store.get_or_create_run(date(2026, 11, 11))
            snapshot = DailySnapshot(
                workflow_run_id=run.workflow_run_id,
                target_date=date(2026, 11, 11),
                organization=Organization(persons=[], departments=[]),
                logs=[],
                submission_status={},
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
            store.save_snapshot(snapshot)
            self.assertEqual(store.load_snapshot(date(2026, 11, 11)), snapshot)

    def test_legacy_state_is_rejected_without_deletion(self):
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "workflow1"
            marker.mkdir()
            with self.assertRaises(WorkflowStateError):
                FileStateStore(root)
            self.assertTrue(marker.exists())


if __name__ == "__main__":
    unittest.main()
