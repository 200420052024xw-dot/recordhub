from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.worklog import (
    DailySnapshot,
    EvaluatorProgress,
    LogEvaluationState,
    SubmissionStatus,
    UnitStatus,
    WorkLog,
)
from recordhub.internal.worklog.units import unit_key


class SnapshotSchemaTests(unittest.TestCase):
    def test_snapshot_round_trips_evaluation_units(self):
        organization = Organization(
            persons=[
                Person(
                    person_id="A",
                    name="张三",
                    role="基层学生",
                    department_id="D",
                    leader_id="B",
                ),
                Person(
                    person_id="B",
                    name="李四",
                    role="骨干学生",
                    department_id="D",
                    leader_id="C",
                ),
                Person(person_id="C", name="王五", role="部长", department_id="D"),
            ],
            departments=[Department(department_id="D", name="D部门", minister_id="C")],
        )
        log = WorkLog(
            log_id="L1",
            submitted_at=datetime.now(timezone.utc),
            person_id="A",
        )
        key = unit_key("L1", "B")
        snapshot = DailySnapshot(
            workflow_run_id="R",
            target_date=date(2026, 10, 29),
            organization=organization,
            logs=[log],
            submission_status={
                "A": SubmissionStatus(
                    person_id="A",
                    submitted=True,
                    log_id="L1",
                    log_ids=["L1"],
                )
            },
            evaluation_units={
                key: LogEvaluationState(
                    log_id="L1",
                    person_id="A",
                    evaluator_id="B",
                    department_ids=["D"],
                    status=UnitStatus.CONFIRMED,
                    positive_final="h+",
                    improvement_final="h-",
                    source="HUMAN",
                )
            },
            evaluators={
                "B": EvaluatorProgress(
                    evaluator_id="B",
                    log_ids=["L1"],
                    unit_keys=[key],
                    closed=True,
                )
            },
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        restored = DailySnapshot.model_validate(snapshot.model_dump(mode="json"))
        self.assertEqual(restored.schema_version, 1)
        self.assertEqual(list(restored.evaluation_units), ["L1:B"])
        self.assertEqual(restored.evaluation_units[key].department_ids, ["D"])
        self.assertEqual(
            (
                restored.evaluation_units[key].source,
                restored.evaluation_units[key].positive_final,
            ),
            ("HUMAN", "h+"),
        )
        self.assertEqual(restored.evaluators["B"].unit_keys, ["L1:B"])


if __name__ == "__main__":
    unittest.main()
