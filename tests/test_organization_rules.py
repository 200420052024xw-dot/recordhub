from __future__ import annotations

import unittest

from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.organization.access import ScopeResolver, member_roles
from recordhub.internal.organization.rules import (
    ROLE_ADMIN,
    ROLE_BACKBONE,
    ROLE_BASIC,
    ROLE_LEADER,
    ROLE_MINISTER,
    backbone_missing_wecom_userid,
    find_anomalies,
    needs_wecom_userid,
    team_leader_id,
)


def person(pid, name, role, department_id=None, leader_id=None, memberships=None,
           wecom_userid=None, wecom_account="default", org_office=None):
    return Person(
        person_id=pid,
        name=name,
        role=role,
        department_id=department_id,
        leader_id=leader_id,
        memberships=memberships or [],
        wecom_userid=wecom_userid,
        wecom_account=wecom_account,
        org_office=org_office,
    )


class OfficeRuleTests(unittest.TestCase):
    def test_admin_office_gets_the_same_scope_as_team_leader(self):
        admin = person("A1", "管理员", ROLE_ADMIN, org_office=ROLE_ADMIN)
        leader = person("L1", "负责人", ROLE_LEADER, org_office=ROLE_LEADER)
        student = person("S1", "学生", ROLE_BASIC, "D1", "B1")
        organization = Organization(
            persons=[admin, leader, student],
            departments=[Department(department_id="D1", name="一部", minister_id="M1")],
            team_leader_id="L1",
        )
        everyone = {item.person_id for item in organization.persons}
        self.assertEqual(everyone, ScopeResolver(organization).allowed_ids(admin))
        self.assertIn(ROLE_ADMIN, member_roles(admin))

    def test_only_one_team_leader_counts(self):
        self.assertIsNone(team_leader_id([person("A", "甲", ROLE_LEADER, org_office=ROLE_LEADER),
                                          person("B", "乙", ROLE_LEADER, org_office=ROLE_LEADER)]))
        self.assertEqual("A", team_leader_id([person("A", "甲", ROLE_LEADER, org_office=ROLE_LEADER)]))

    def test_anomaly_requires_exactly_one_team_leader(self):
        one = [person("A", "甲", ROLE_LEADER, org_office=ROLE_LEADER)]
        two = one + [person("B", "乙", ROLE_LEADER, org_office=ROLE_LEADER)]
        self.assertNotIn("必须且只能配置一名团队负责人", find_anomalies([], one))
        self.assertIn("必须且只能配置一名团队负责人", find_anomalies([], two))
        self.assertIn("必须且只能配置一名团队负责人", find_anomalies([], []))


class WeComUserIdRuleTests(unittest.TestCase):
    def test_backbone_in_a_second_department_needs_wecom_userid(self):
        student = person(
            "S1",
            "曹淑婷",
            ROLE_BASIC,
            "D1",
            "B1",
            [
                Membership(department_id="D1", role=ROLE_BASIC, leader_id="B1", primary=True),
                Membership(department_id="D2", role=ROLE_BACKBONE, leader_id="M2"),
            ],
        )
        self.assertTrue(needs_wecom_userid(student))
        self.assertEqual([student], backbone_missing_wecom_userid([student]))

    def test_minister_and_office_need_wecom_userid(self):
        self.assertTrue(needs_wecom_userid(person("M1", "部长", ROLE_MINISTER, "D1")))
        self.assertTrue(needs_wecom_userid(person("A1", "管理", ROLE_ADMIN, org_office=ROLE_ADMIN)))

    def test_plain_student_does_not_need_wecom_userid(self):
        self.assertFalse(needs_wecom_userid(person("S1", "学生", ROLE_BASIC, "D1", "B1")))

    def test_person_carries_the_wecom_account_and_userid(self):
        member = person("M1", "部长", ROLE_MINISTER, "D1",
                        wecom_userid="zhangsan", wecom_account="corp-a")
        self.assertEqual("zhangsan", member.wecom_userid)
        self.assertEqual("corp-a", member.wecom_account)

    def test_default_wecom_account_is_used_when_unset(self):
        member = person("M1", "部长", ROLE_MINISTER, "D1")
        self.assertEqual("default", member.wecom_account)
        self.assertIsNone(member.wecom_userid)

    def test_person_rejects_the_removed_open_id_field(self):
        with self.assertRaises(Exception):
            Person(person_id="M1", name="部长", role=ROLE_MINISTER, open_id="ou_x")


class MembershipRoleRuleTests(unittest.TestCase):
    def test_office_role_is_rejected_inside_a_department(self):
        person_with_office_tenure = person(
            "P1",
            "甲",
            ROLE_LEADER,
            "D1",
            None,
            [Membership(department_id="D1", role=ROLE_LEADER, primary=True)],
        )
        anomalies = find_anomalies(
            [Department(department_id="D1", name="一部", minister_id="P1")],
            [person_with_office_tenure],
        )
        self.assertTrue(any("角色无效" in item for item in anomalies))


if __name__ == "__main__":
    unittest.main()