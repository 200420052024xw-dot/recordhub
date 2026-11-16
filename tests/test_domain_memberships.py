from __future__ import annotations

import unittest

from data.repositories import OrganizationRepository
from schema import Department, Membership, Organization, Person


def person(pid, name, role, department_id, leader_id, memberships=None,
           open_id=None):
    return Person(person_id=pid, name=name, role=role,
                  department_id=department_id, leader_id=leader_id,
                  memberships=memberships or [], open_id=open_id)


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


class OpenIdAnomalyTests(unittest.TestCase):
    @staticmethod
    def organization(backbone_open_id):
        return Organization(
            persons=[
                person("M1", "部长", "部长", "D1", "", open_id="ou_m"),
                person("B1", "骨干", "骨干学生", "D1", "M1",
                       open_id=backbone_open_id),
                person("S1", "基层", "基层学生", "D1", "B1"),
                person("TL", "负责人", "团队负责人", "", "", open_id="ou_tl"),
            ],
            departments=[Department(department_id="D1", name="一部",
                                    minister_id="M1")],
            team_leader_id="TL",
        )

    def test_backbone_needs_open_id(self):
        org = self.organization(backbone_open_id=None)
        missing = OrganizationRepository.backbone_missing_open_id(org.persons)
        self.assertIn("B1", [person.person_id for person in missing])

    def test_plain_student_does_not_need_open_id(self):
        org = self.organization(backbone_open_id="ou_b")
        missing = OrganizationRepository.backbone_missing_open_id(org.persons)
        self.assertNotIn("S1", [person.person_id for person in missing])


if __name__ == "__main__":
    unittest.main()
