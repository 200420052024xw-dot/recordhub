from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.organization import (
    Department,
    Membership,
    Organization,
    Person,
)
from recordhub.internal.worklog.models import WorkLogSubmission, submission_key
from recordhub.internal.worklog.submission import (
    SubmissionPolicy,
    SubmitWorkLog,
    WorkLogSubmissionService,
    submittable_departments,
)

DAY = date(2026, 11, 11)


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 11, 11, 12, 0, tzinfo=SHANGHAI)


class StaticOrganization:
    def __init__(self, organization: Organization) -> None:
        self.organization = organization

    def get(self) -> Organization:
        return self.organization


class MemoryInbox:
    """内存暂存箱：按 submission_key 存放，一人一个部门一条。"""

    def __init__(self) -> None:
        self.rows: dict[str, WorkLogSubmission] = {}

    def save(self, submission: WorkLogSubmission) -> None:
        self.rows[submission_key(submission)] = submission

    def save_many(self, submissions: list[WorkLogSubmission]) -> None:
        for submission in submissions:
            self.save(submission)

    def pending(self, target_date: date) -> dict[str, WorkLogSubmission]:
        return {
            key: item
            for key, item in self.rows.items()
            if item.target_date == target_date
        }

    def discard(self, submission: WorkLogSubmission) -> None:
        self.rows.pop(submission_key(submission), None)


def build_organization(*, d02_active: bool = True) -> Organization:
    return Organization(
        persons=[
            Person(
                person_id="J1",
                name="徐婉婷",
                role="基层学生",
                department_id="D01",
                memberships=[
                    Membership(department_id="D01", role="基层学生", primary=True),
                    Membership(department_id="D02", role="基层学生"),
                ],
            ),
            Person(
                person_id="B1",
                name="王金丰",
                role="骨干学生",
                department_id="D01",
            ),
        ],
        departments=[
            Department(department_id="D01", name="技术部", minister_id="B1"),
            Department(
                department_id="D02",
                name="运营部",
                minister_id="B1",
                active=d02_active,
            ),
        ],
    )


def build_service(
    inbox: MemoryInbox,
    organization: Organization,
) -> WorkLogSubmissionService:
    return WorkLogSubmissionService(
        clock=FixedClock(),
        organization=StaticOrganization(organization),
        inbox=inbox,
        writer=None,
        policy=SubmissionPolicy(
            submit_opens_at="00:00",
            submit_closes_at="23:59",
            archive_at="01:00",
        ),
    )


def submit_request(**kwargs) -> SubmitWorkLog:
    payload = {
        "person_id": "J1",
        "progress": "进展",
        "difficulties": "困难",
        "reflection": "反思",
        "other": "其他",
    }
    payload.update(kwargs)
    return SubmitWorkLog(**payload)


def staged(department_id: str = "D02") -> WorkLogSubmission:
    return WorkLogSubmission(
        submission_id="OLD",
        person_id="J1",
        name="徐婉婷",
        role="基层学生",
        department_name="运营部",
        department_id=department_id,
        submitted_at=datetime(2026, 11, 11, 9, 0, tzinfo=timezone.utc),
        target_date=DAY,
        progress="旧内容",
    )


class SubmittableDepartmentTests(unittest.TestCase):
    def test_submittable_departments_excludes_inactive(self):
        organization = build_organization(d02_active=False)
        person = organization.person_map()["J1"]
        self.assertEqual(submittable_departments(person, organization), ["D01"])


class SubmissionCoverageTests(unittest.TestCase):
    def test_submit_partial_resubmission_reports_not_covered(self):
        inbox = MemoryInbox()
        inbox.save(staged("D02"))
        service = build_service(inbox, build_organization())
        result = service.submit(submit_request(department_ids=["D01"]))
        self.assertEqual(result.code, "OK")
        self.assertEqual(result.submitted_department_ids, ["D01"])
        self.assertEqual(result.not_covered, ["D02"])

    def test_submit_full_fanout_has_empty_not_covered(self):
        inbox = MemoryInbox()
        service = build_service(inbox, build_organization())
        result = service.submit(submit_request(department_ids=None))
        self.assertEqual(result.code, "OK")
        self.assertEqual(result.submitted_department_ids, ["D01", "D02"])
        self.assertEqual(result.not_covered, [])

    def test_submit_rejects_inactive_department_selection(self):
        service = build_service(MemoryInbox(), build_organization(d02_active=False))
        result = service.submit(submit_request(department_ids=["D02"]))
        self.assertEqual(result.code, "DEPARTMENT_UNKNOWN")

    def test_not_covered_skips_departments_that_are_no_longer_submittable(self):
        """今天早些时候交了 D02，现在 D02 已停用 → 不用再提醒补交 D02。"""
        inbox = MemoryInbox()
        inbox.save(staged("D02"))
        service = build_service(inbox, build_organization(d02_active=False))
        result = service.submit(submit_request(department_ids=["D01"]))
        self.assertEqual(result.code, "OK")
        self.assertEqual(result.submitted_department_ids, ["D01"])
        self.assertEqual(result.not_covered, [])


if __name__ == "__main__":
    unittest.main()
