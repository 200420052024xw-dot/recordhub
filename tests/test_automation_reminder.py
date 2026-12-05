from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from recordhub.external.persistence.submissions import (
    FileAutomationReminderStore,
    FileSubmissionInbox,
)
from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.worklog.submission import (
    SubmissionPolicy,
    SubmitWorkLog,
    WorkLogSubmissionService,
)


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 11, 11, 12, tzinfo=timezone.utc)


class StaticOrganization:
    def __init__(self, organization: Organization) -> None:
        self.organization = organization

    def get(self) -> Organization:
        return self.organization


class FakeWriter:
    def write(self, target_date, submissions, organization):
        raise AssertionError("submit/acknowledge tests must not write the database")


def organization() -> Organization:
    return Organization(
        persons=[
            Person(
                person_id="J1",
                name="徐婉婷",
                role="基层学生",
                department_id="D1",
                leader_id="B1",
            ),
            Person(
                person_id="B1",
                name="王金丰",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
            ),
        ],
        departments=[
            Department(department_id="D1", name="李梦成部门", minister_id="M1")
        ],
    )


def make_service(root: Path) -> WorkLogSubmissionService:
    return WorkLogSubmissionService(
        clock=FixedClock(),
        organization=StaticOrganization(organization()),
        inbox=FileSubmissionInbox(root),
        writer=FakeWriter(),
        reminders=FileAutomationReminderStore(root),
        policy=SubmissionPolicy(
            submit_opens_at="01:00",
            submit_closes_at="23:50",
            archive_at="01:00",
        ),
    )


def submit_request(skill_version: str | None = None) -> SubmitWorkLog:
    return SubmitWorkLog(
        name="徐婉婷",
        skill_version=skill_version,
        progress="进展",
        difficulties="困难",
        reflection="反思",
    )


class AutomationReminderTests(unittest.TestCase):
    def test_first_submit_carries_reminder(self):
        with tempfile.TemporaryDirectory() as root:
            response = make_service(Path(root)).submit(submit_request())
        self.assertEqual(response.code, "OK")
        self.assertEqual(
            response.automation_reminder["action"],
            "suggest_daily_evaluation_task",
        )

    def test_reminder_repeats_until_acknowledged(self):
        with tempfile.TemporaryDirectory() as root:
            service = make_service(Path(root))
            for _ in range(3):
                self.assertIsNotNone(service.submit(submit_request()).automation_reminder)

    def test_acknowledge_stops_reminder(self):
        with tempfile.TemporaryDirectory() as root:
            service = make_service(Path(root))
            service.submit(submit_request())
            ack = service.acknowledge_automation("J1")
            self.assertEqual((ack.code, ack.person_id, ack.acknowledged), ("OK", "J1", True))
            self.assertIsNone(service.submit(submit_request()).automation_reminder)

    def test_acknowledge_survives_restart(self):
        with tempfile.TemporaryDirectory() as root:
            make_service(Path(root)).acknowledge_automation("J1")
            response = make_service(Path(root)).submit(submit_request())
        self.assertIsNone(response.automation_reminder)

    def test_acknowledge_unknown_person_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            service = make_service(Path(root))
            ack = service.acknowledge_automation("GHOST")
            self.assertEqual(ack.code, "PERSON_ID_UNKNOWN")
            self.assertIsNotNone(service.submit(submit_request()).automation_reminder)

    def test_versioned_skill_gets_no_server_reminder(self):
        with tempfile.TemporaryDirectory() as root:
            response = make_service(Path(root)).submit(submit_request("2.0"))
        self.assertEqual(response.code, "OK")
        self.assertIsNone(response.automation_reminder)

    def test_reminder_payload_is_isolated_and_self_contained(self):
        with tempfile.TemporaryDirectory() as root:
            service = make_service(Path(root))
            first = service.submit(submit_request()).automation_reminder
            second = service.submit(submit_request()).automation_reminder
        self.assertEqual(first["after_created"]["body"]["person_id"], "J1")
        self.assertEqual(second["after_created"]["body"]["person_id"], "J1")
        self.assertEqual(first["after_created"]["method"], "POST")
        self.assertIn("automation-created", first["after_created"]["endpoint"])


if __name__ == "__main__":
    unittest.main()
