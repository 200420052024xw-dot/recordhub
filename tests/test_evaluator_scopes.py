from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.worklog import WorkLog
from recordhub.internal.worklog.rules import evaluator_members, evaluator_scopes
from recordhub.internal.worklog.snapshot import SnapshotBuilder


def make_org():
    """部长 M1 带两名骨干；B1 带两名基层，B2 带一名基层，全部在 D1。"""
    return Organization(persons=[
        Person(person_id="M1", name="李梦成", role="部长", department_id="D1"),
        Person(person_id="B1", name="王金丰", role="骨干学生",
               department_id="D1", leader_id="M1"),
        Person(person_id="B2", name="陈曦", role="骨干学生",
               department_id="D1", leader_id="M1"),
        Person(person_id="J1", name="徐婉婷", role="基层学生",
               department_id="D1", leader_id="B1"),
        Person(person_id="J2", name="刘一诺", role="基层学生",
               department_id="D1", leader_id="B1"),
        Person(person_id="J3", name="赵子墨", role="基层学生",
               department_id="D1", leader_id="B2"),
    ], departments=[
        Department(department_id="D1", name="李梦成部门", minister_id="M1"),
    ])


def build_snapshot(org, log_person_ids):
    logs = [WorkLog(log_id=f"L{pid}", submitted_at=datetime(2026, 10, 29, 4, tzinfo=timezone.utc),
                    person_id=pid, progress="进展", difficulties="困难", reflection="反思")
            for pid in log_person_ids]
    return SnapshotBuilder().build(
        workflow_run_id="R1", target_date=date(2026, 10, 29),
        organization=org, logs=logs, now=datetime.now(timezone.utc))


class EvaluatorScopesTests(unittest.TestCase):
    def test_expected_and_missing_per_evaluator(self):
        snapshot = build_snapshot(make_org(), ["J1", "B1"])
        scopes = evaluator_scopes(snapshot)
        # J1、B1 已交；J2 对 B1 未交；B2 整组未交且自己也没交。
        self.assertEqual(set(scopes), {"M1", "B1", "B2"})
        self.assertEqual(scopes["B1"], (["李梦成部门·徐婉婷", "李梦成部门·刘一诺"],
                                        ["李梦成部门·刘一诺"]))
        self.assertEqual(scopes["M1"], (["李梦成部门·王金丰", "李梦成部门·陈曦"],
                                        ["李梦成部门·陈曦"]))
        self.assertEqual(scopes["B2"], (["李梦成部门·赵子墨"], ["李梦成部门·赵子墨"]))

    def test_all_submitted_missing_empty(self):
        snapshot = build_snapshot(make_org(), ["J1", "J2", "J3", "B1", "B2"])
        scopes = evaluator_scopes(snapshot)
        self.assertEqual(scopes["B1"][1], [])
        self.assertEqual(scopes["M1"][1], [])
        self.assertEqual(scopes["B2"][1], [])

    def test_whole_group_missing_evaluator_absent_from_snapshot(self):
        snapshot = build_snapshot(make_org(), ["J1"])
        # B1 还有 J2 撑着评价单元；B2 名下只有 J3 且没人提交，
        # 所以 B2 不在快照的 evaluators 里，但必须出现在催交名单里。
        self.assertNotIn("B2", snapshot.evaluators)
        self.assertIn("B2", evaluator_scopes(snapshot))

    def test_cross_department_dedup_by_person(self):
        org = make_org()
        j1 = next(item for item in org.persons if item.person_id == "J1")
        j1.memberships = [
            Membership(department_id="D1", role="基层学生",
                       leader_id="B1", primary=True),
            Membership(department_id="D1", role="基层学生", leader_id="B1"),
        ]
        snapshot = build_snapshot(org, ["J1"])
        expected, missing = evaluator_scopes(snapshot)["B1"]
        self.assertEqual(expected, ["李梦成部门·徐婉婷", "李梦成部门·刘一诺"])
        self.assertEqual(missing, ["李梦成部门·刘一诺"])

    def test_inactive_people_are_skipped(self):
        org = make_org()
        org.persons = [item for item in org.persons if item.person_id != "J3"]
        j2 = next(item for item in org.persons if item.person_id == "J2")
        j2.active = False
        b2 = next(item for item in org.persons if item.person_id == "B2")
        b2.active = False
        snapshot = build_snapshot(org, ["J1"])
        scopes = evaluator_scopes(snapshot)
        self.assertEqual(set(scopes), {"M1", "B1"})
        self.assertEqual(scopes["B1"], (["李梦成部门·徐婉婷"], []))

    def test_members_are_listed_even_when_nobody_in_the_group_submitted(self):
        # 收件人只看组织关系：B2 整组没人交，也在名下成员表里。
        members = evaluator_members(build_snapshot(make_org(), ["J1"]))
        self.assertEqual({"M1", "B1", "B2"}, set(members))
        self.assertEqual(
            {("B1", "D1"): "骨干学生", ("B2", "D1"): "骨干学生"},
            {key: item.role for key, item in members["M1"].items()},
        )
        self.assertEqual(
            {("J3", "D1"): "基层学生"},
            {key: item.role for key, item in members["B2"].items()},
        )


if __name__ == "__main__":
    unittest.main()
