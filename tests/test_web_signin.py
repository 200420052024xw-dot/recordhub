from __future__ import annotations

import unittest

from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.web import WebSignIn, mobile_tail
from recordhub.internal.web.signin import identify


class StaticOrganization:
    def __init__(self, organization):
        self.organization = organization

    def get(self):
        return self.organization


def directory(*persons):
    return StaticOrganization(
        Organization(
            persons=list(persons),
            departments=[Department(department_id="D1", name="技术部", minister_id="M1")],
        )
    )


def person(person_id, name, mobile, *, active=True):
    return Person(
        person_id=person_id,
        name=name,
        role="基层学生",
        department_id="D1",
        leader_id="B1",
        mobile=mobile,
        active=active,
    )


class MobileTailTests(unittest.TestCase):
    def test_tail_ignores_non_digits(self):
        self.assertEqual(mobile_tail("+86 138-0000-1024"), "1024")

    def test_short_number_has_no_tail(self):
        self.assertEqual(mobile_tail("123"), "")

    def test_missing_mobile_has_no_tail(self):
        self.assertEqual(mobile_tail(None), "")


class WebSignInTests(unittest.TestCase):
    def test_name_and_tail_identify_the_person(self):
        service = WebSignIn(organization=directory(person("P1", "李昂", "13800001024")))
        found = service.sign_in("李昂", "1024")
        self.assertIsNotNone(found)
        self.assertEqual(found.person_id, "P1")

    def test_wrong_tail_fails(self):
        service = WebSignIn(organization=directory(person("P1", "李昂", "13800001024")))
        self.assertIsNone(service.sign_in("李昂", "9999"))

    def test_unknown_name_fails(self):
        service = WebSignIn(organization=directory(person("P1", "李昂", "13800001024")))
        self.assertIsNone(service.sign_in("周宁", "1024"))

    def test_same_name_with_different_tails_identifies_each(self):
        service = WebSignIn(
            organization=directory(
                person("P1", "李昂", "13800001024"),
                person("P2", "李昂", "13900002048"),
            )
        )
        self.assertEqual(service.sign_in("李昂", "2048").person_id, "P2")

    def test_same_name_with_same_tail_is_ambiguous(self):
        service = WebSignIn(
            organization=directory(
                person("P1", "李昂", "13800001024"),
                person("P2", "李昂", "13900001024"),
            )
        )
        self.assertIsNone(service.sign_in("李昂", "1024"))

    def test_inactive_person_fails(self):
        service = WebSignIn(
            organization=directory(person("P1", "李昂", "13800001024", active=False))
        )
        self.assertIsNone(service.sign_in("李昂", "1024"))

    def test_person_without_mobile_fails(self):
        service = WebSignIn(organization=directory(person("P1", "李昂", None)))
        self.assertIsNone(service.sign_in("李昂", "1024"))

    def test_blank_input_fails(self):
        service = WebSignIn(organization=directory(person("P1", "李昂", "13800001024")))
        self.assertIsNone(service.sign_in("  ", "1024"))
        self.assertIsNone(service.sign_in("李昂", ""))


class IdentifyTests(unittest.TestCase):
    def test_identify_ok_with_unique_name_and_code(self):
        org = directory(person("P1", "王小明", "13812345678"))
        status, found = identify(org, "王小明", "5678")
        self.assertEqual(status, "OK")
        self.assertIsNotNone(found)
        self.assertEqual(found.person_id, "P1")

    def test_identify_unknown_name_is_no_person(self):
        org = directory(person("P1", "王小明", "13812345678"))
        self.assertEqual(identify(org, "李四", "5678"), ("NO_PERSON", None))

    def test_identify_duplicate_name_resolved_by_code(self):
        org = directory(
            person("P1", "王小明", "13800009999"),
            person("P2", "王小明", "13812345678"),
        )
        status, found = identify(org, "王小明", "5678")
        self.assertEqual(status, "OK")
        self.assertIsNotNone(found)
        self.assertEqual(found.person_id, "P2")

    def test_identify_duplicate_name_same_tail_is_conflict(self):
        org = directory(
            person("P1", "王小明", "13812345678"),
            person("P2", "王小明", "13912345678"),
        )
        self.assertEqual(identify(org, "王小明", "5678"), ("IDENTITY_CONFLICT", None))

    def test_identify_wrong_code_is_conflict(self):
        org = directory(person("P1", "王小明", "13812345678"))
        self.assertEqual(identify(org, "王小明", "9999"), ("IDENTITY_CONFLICT", None))

    def test_identify_missing_mobile_is_conflict(self):
        org = directory(person("P1", "王小明", ""))
        self.assertEqual(identify(org, "王小明", "5678"), ("IDENTITY_CONFLICT", None))

    def test_identify_blank_input_is_conflict(self):
        org = directory(person("P1", "王小明", "13812345678"))
        self.assertEqual(identify(org, "  ", "5678"), ("IDENTITY_CONFLICT", None))
        self.assertEqual(identify(org, "王小明", ""), ("IDENTITY_CONFLICT", None))


if __name__ == "__main__":
    unittest.main()
