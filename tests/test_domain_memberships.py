from __future__ import annotations

import unittest

from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.organization.rules import backbone_missing_wecom_userid


def person(pid, name, role, department_id, leader_id, memberships=None,
           wecom_userid=None):
    return Person(person_id=pid, name=name, role=role,
                  department_id=department_id, leader_id=leader_id,
                  memberships=memberships or [], wecom_userid=wecom_userid)


class OrganizationMembershipTests(unittest.TestCase):
    def test_legacy_person_synthesizes_primary_membership(self):
        p = person("P1", "张三", "基层学生", "D1", "B1")
        self.assertEqual(p.membership_list(), [
            Membership(department_id="D1", role="基层学生",
                       leader_id="B1", primary=True)])

    def test_memberships_query_across_departments(self):
        xu = person("XU", "徐婉婷", "骨干学生", "D1", "M1", [
            Membership(department_id="D1", role="骨干学生",
                       leader_id="M1", primary=True),
            Membership(department_id="D2", role="骨干学生", leader_id="M2"),
        ])
        org = Organization(persons=[xu], departments=[])
        self.assertEqual(org.departments_of("XU"), ["D1", "D2"])
        self.assertEqual(org.evaluator_for("XU", "D2"), "M2")
        self.assertEqual(len(org.members_in_department("D2")), 1)
        self.assertEqual(org.members_in_department("D2")[0][1].leader_id, "M2")

    def test_subordinates_dedupe_same_person(self):
        xu = person("XU", "徐婉婷", "骨干学生", "D1", "M1", [
            Membership(department_id="D1", role="骨干学生",
                       leader_id="M1", primary=True),
            Membership(department_id="D2", role="骨干学生", leader_id="M1"),
        ])
        org = Organization(persons=[xu], departments=[])
        self.assertEqual([p.person_id for p in org.subordinates()["M1"]], ["XU"])


class WecomUseridAnomalyTests(unittest.TestCase):
    @staticmethod
    def organization(backbone_wecom_userid):
        return Organization(
            persons=[
                person("M1", "部长", "部长", "D1", "", wecom_userid="m1"),
                person("B1", "骨干", "骨干学生", "D1", "M1",
                       wecom_userid=backbone_wecom_userid),
                person("S1", "基层", "基层学生", "D1", "B1"),
                person("TL", "负责人", "团队负责人", "", "", wecom_userid="tl"),
            ],
            departments=[Department(department_id="D1", name="一部",
                                    minister_id="M1")],
            team_leader_id="TL",
        )

    def test_backbone_needs_wecom_userid(self):
        org = self.organization(backbone_wecom_userid=None)
        missing = backbone_missing_wecom_userid(org.persons)
        self.assertIn("B1", [person.person_id for person in missing])

    def test_plain_student_does_not_need_wecom_userid(self):
        org = self.organization(backbone_wecom_userid="b1")
        missing = backbone_missing_wecom_userid(org.persons)
        self.assertNotIn("S1", [person.person_id for person in missing])


if __name__ == "__main__":
    unittest.main()
