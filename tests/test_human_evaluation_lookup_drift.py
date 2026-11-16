"""「日志原文」Lookup 跨天后会漂移，历史核对不能把它当硬条件。"""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from schema import Department, Organization, Person, TableConfig, TableDefinition, WorkLog
from workflow1.evaluations import HumanEvaluationRepository
from workflow1.snapshot import SnapshotBuilder

FIELDS = {
    "evaluation_id": "评价编号",
    "source_log": "日志原文",
    "evaluated_at": "评价时间",
    "submitted_by": "填写人",
    "positive_final": "肯定之处_人工",
    "improvement_final": "改进之处_人工",
    "positive_confirmed": "肯定之处_AI是否确认",
    "improvement_confirmed": "需改进之处_AI是否确认：",
    "basic_name": "被审核基层：",
}

CONFIG = TableConfig(tables={
    "human_evaluations": TableDefinition(table_id="tbl-minister", fields=FIELDS),
    "human_evaluations_backbone": TableDefinition(table_id="tbl-backbone", fields=FIELDS),
})


def organization() -> Organization:
    return Organization(persons=[
        Person(person_id="QYZ", name="全烨泽", role="基层学生",
               department_id="D1", leader_id="WZX"),
        Person(person_id="WZX", name="王治贤", role="骨干学生",
               department_id="D1", leader_id="M1"),
        Person(person_id="M1", name="部长", role="部长", department_id="D1"),
    ], departments=[Department(department_id="D1", name="部门", minister_id="M1")])


def snapshot(logs: list[WorkLog]):
    snap = SnapshotBuilder().build(
        workflow_run_id="R", target_date=date(2026, 11, 8),
        organization=organization(), logs=logs, now=datetime.now(timezone.utc))
    for unit in snap.evaluation_units.values():
        unit.positive_ai = "AI肯定"
        unit.improvement_ai = "AI改进"
    for state in snap.ai_evaluations.values():
        state.positive_ai = "AI肯定"
        state.improvement_ai = "AI改进"
    return snap


def log(log_id: str = "1545", progress: str = "SOP 体系") -> WorkLog:
    return WorkLog(log_id=log_id,
                   submitted_at=datetime(2026, 11, 8, 13, 22, tzinfo=timezone.utc),
                   person_id="QYZ", progress=progress,
                   difficulties="困难", reflection="反思")


def record(source_log: str) -> dict:
    return {
        "record_id": "rec-0421",
        "_table_id": "tbl-backbone",
        "fields": {
            "评价编号": "PJ-0421",
            "被审核基层：": "全烨泽",
            "填写人": [{"name": "王治贤"}],
            "评价时间": 1794222744179,
            "肯定之处_AI是否确认": "确认无误",
            "需改进之处_AI是否确认：": "确认无误",
            "肯定之处_人工": "",
            "改进之处_人工": "",
            "日志原文": source_log,
        },
    }


class SourceLogLookupDriftTests(unittest.TestCase):
    def setUp(self):
        self.repo = HumanEvaluationRepository(
            bitable=None, config=CONFIG, cutoff_at="21:50")

    def test_stale_lookup_still_matches_the_only_unit_of_that_day(self):
        snap = snapshot([log()])
        with self.assertLogs("workflow1.evaluations", level="WARNING"):
            parsed = self.repo.parse(snap, record("工作进展:别人今天的日志"))
        self.assertIsNotNone(parsed)
        key, evaluation = parsed
        self.assertEqual(key, "1545:WZX")
        self.assertEqual(evaluation.positive, "AI肯定")
        self.assertEqual(evaluation.source, "HUMAN")

    def test_matching_lookup_still_wins(self):
        snap = snapshot([log()])
        parsed = self.repo.parse(snap, record(log().content()))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], "1545:WZX")

    def test_stale_lookup_never_guesses_between_multiple_logs(self):
        snap = snapshot([log("1545", "SOP 体系"), log("1546", "另一条日志")])
        with self.assertLogs("workflow1.evaluations", level="WARNING"):
            with self.assertRaises(ValueError):
                self.repo.parse(snap, record("工作进展:别人今天的日志"))


if __name__ == "__main__":
    unittest.main()
