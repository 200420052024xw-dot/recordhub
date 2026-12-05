from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.periodic_analysis.materials import MaterialPreparer
from recordhub.internal.worklog import WorkLog
from recordhub.internal.worklog.snapshot import SnapshotBuilder


class StaticSource:
    def __init__(self, snapshots):
        self.items = snapshots

    def snapshots(self, start, end):
        return {
            day: snapshot
            for day, snapshot in self.items.items()
            if start <= day <= end
        }

    def versions(self, start, end):
        return tuple((day, "1") for day in sorted(self.items))


class MaterialPreparerTests(unittest.TestCase):
    def test_prepares_complete_material(self):
        organization = Organization(
            persons=[
                Person(
                    person_id="M1",
                    name="部长",
                    role="部长",
                    department_id="D1",
                ),
                Person(
                    person_id="B1",
                    name="骨干",
                    role="骨干学生",
                    department_id="D1",
                    leader_id="M1",
                ),
                Person(
                    person_id="J1",
                    name="基层",
                    role="基层学生",
                    department_id="D1",
                    leader_id="B1",
                ),
            ],
            departments=[Department(department_id="D1", name="部门", minister_id="M1")],
        )
        snapshot = SnapshotBuilder().build(
            workflow_run_id="R",
            target_date=date(2026, 11, 10),
            organization=organization,
            logs=[
                WorkLog(
                    log_id="L1",
                    submitted_at=datetime(2026, 11, 10, 4, tzinfo=timezone.utc),
                    person_id="J1",
                    progress="进展",
                    difficulties="困难",
                    reflection="反思",
                )
            ],
            now=datetime.now(timezone.utc),
        )
        for state in snapshot.ai_evaluations.values():
            state.positive_ai = "肯定"
            state.improvement_ai = "改进"
            state.status = state.status.CONFIRMED
        for unit in snapshot.evaluation_units.values():
            unit.status = unit.status.CONFIRMED
            unit.confirmed_at = datetime.now(timezone.utc)
        preparer = MaterialPreparer(StaticSource({date(2026, 11, 10): snapshot}))
        prepared = preparer.prepare(
            run_id="RUN",
            start=date(2026, 11, 10),
            end=date(2026, 11, 10),
            department_ids=["D1"],
        )
        self.assertTrue(prepared.input.scope.complete)
        self.assertEqual(len(prepared.input.records), 2)
        self.assertEqual(sum(record.submitted for record in prepared.input.records), 1)
        self.assertEqual(prepared.statistics.submitted_person_days, 1)


if __name__ == "__main__":
    unittest.main()
