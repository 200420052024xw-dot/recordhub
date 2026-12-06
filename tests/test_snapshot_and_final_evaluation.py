from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.worklog import LogEvaluationState, UnitStatus, WorkLog
from recordhub.internal.worklog.final_evaluation import render_final_evaluation
from recordhub.internal.worklog.snapshot import SnapshotBuilder
from recordhub.internal.worklog.units import unit_key, units_for_log


def make_org():
    xu = Person(person_id="XU", name="徐婉婷", role="骨干学生",
                department_id="D1", leader_id="M1", memberships=[
                    Membership(department_id="D1", role="骨干学生",
                               leader_id="M1", primary=True),
                    Membership(department_id="D2", role="骨干学生", leader_id="M2"),
                ])
    return Organization(persons=[
        xu,
        Person(person_id="M1", name="李梦成", role="部长", department_id="D1"),
        Person(person_id="M2", name="廖云燕", role="部长", department_id="D2"),
    ], departments=[
        Department(department_id="D1", name="李梦成部门", minister_id="M1"),
        Department(department_id="D2", name="廖云燕部门", minister_id="M2"),
    ])


def make_log(log_id, department_id=None):
    return WorkLog(
        log_id=log_id,
        submitted_at=datetime(2026, 10, 29, 4, tzinfo=timezone.utc),
        person_id="XU",
        department_id=department_id,
        progress="进展",
        difficulties="困难",
        reflection="反思",
    )


def make_snapshot(logs=None):
    org = make_org()
    logs = logs if logs is not None else [make_log("L1", "D1")]
    return SnapshotBuilder().build(
        workflow_run_id="R1", target_date=date(2026, 10, 29),
        organization=org, logs=logs, now=datetime.now(timezone.utc))


class SnapshotUnitTests(unittest.TestCase):
    def test_one_log_per_department_one_unit_each(self):
        snap = make_snapshot([make_log("L1", "D1"), make_log("L2", "D2")])
        self.assertEqual(len(snap.evaluation_units), 2)
        self.assertEqual(len(snap.ai_evaluations), 2)
        self.assertEqual(len(units_for_log(snap, "L1")), 1)
        self.assertEqual(
            [unit.evaluator_id for unit in units_for_log(snap, "L1")], ["M1"]
        )
        self.assertEqual(
            [unit.evaluator_id for unit in units_for_log(snap, "L2")], ["M2"]
        )

    def test_log_without_department_falls_back_to_home(self):
        snap = make_snapshot([make_log("L1")])
        self.assertEqual(list(snap.evaluation_units), ["L1:M1"])
        self.assertEqual(snap.evaluation_units["L1:M1"].department_ids, ["D1"])

    def test_same_evaluator_across_departments_keeps_one_unit_per_log(self):
        org = make_org()
        xu = org.persons[0]
        xu.memberships[1].leader_id = "M1"
        m1 = next(item for item in org.persons if item.person_id == "M1")
        m1.memberships = [
            Membership(department_id="D1", role="部长",
                       leader_id=None, primary=True),
            Membership(department_id="D2", role="部长", leader_id=None),
        ]
        snap = SnapshotBuilder().build(
            workflow_run_id="R2", target_date=date(2026, 10, 29),
            organization=org,
            logs=[make_log("L2", "D1"), make_log("L3", "D2")],
            now=datetime.now(timezone.utc))
        self.assertEqual(sorted(snap.evaluation_units), ["L2:M1", "L3:M1"])
        self.assertEqual(snap.evaluation_units["L2:M1"].department_ids, ["D1"])
        self.assertEqual(snap.evaluation_units["L3:M1"].department_ids, ["D2"])


class FinalEvaluationTests(unittest.TestCase):
    def test_all_ai_writes_one_marked_segment(self):
        snap = make_snapshot()
        ai = snap.ai_evaluations["L1"]
        ai.positive_ai = "AI肯定"
        ai.improvement_ai = "AI改进"
        for unit in snap.evaluation_units.values():
            unit.status = UnitStatus.WAITING_CONFIRMATION
        text = render_final_evaluation(snap, "L1")
        self.assertEqual(text.count("AI肯定"), 1)
        self.assertEqual(text.count("注：本条评价由 AI 生成，无上级确认"), 1)

    def test_single_human_unit_has_no_ai_mark(self):
        snap = make_snapshot()
        human = snap.evaluation_units[unit_key("L1", "M1")]
        human.source = "HUMAN"
        human.status = UnitStatus.CONFIRMED
        human.positive_final = "人工肯定"
        human.improvement_final = "人工改进"
        text = render_final_evaluation(snap, "L1")
        self.assertIn("人工肯定", text)
        self.assertNotIn("注：本条评价由 AI 生成，无上级确认", text)

    def test_legacy_two_units_still_merge(self):
        snap = make_snapshot()
        ai = snap.ai_evaluations["L1"]
        ai.positive_ai = "AI肯定"
        ai.improvement_ai = "AI改进"
        # 旧快照里一条日志可能带两个评价单元，合并逻辑必须继续可用。
        extra = LogEvaluationState(
            log_id="L1", person_id="XU", evaluator_id="M2", department_ids=["D2"]
        )
        snap.evaluation_units[unit_key("L1", "M2")] = extra
        human = snap.evaluation_units[unit_key("L1", "M1")]
        human.source = "HUMAN"
        human.status = UnitStatus.CONFIRMED
        human.positive_final = "人工肯定"
        human.improvement_final = "人工改进"
        text = render_final_evaluation(snap, "L1")
        self.assertIn("人工肯定", text)
        self.assertIn("AI肯定", text)
        self.assertEqual(text.count("注：本条评价由 AI 生成，无上级确认"), 1)

    def test_ai_failure(self):
        snap = make_snapshot()
        ai = snap.ai_evaluations["L1"]
        ai.fallback = "failed"
        for unit in snap.evaluation_units.values():
            unit.status = UnitStatus.WAITING_CONFIRMATION
        self.assertEqual(render_final_evaluation(snap, "L1"), "评价生成失败")


if __name__ == "__main__":
    unittest.main()
