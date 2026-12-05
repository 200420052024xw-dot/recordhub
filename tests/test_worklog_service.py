from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone

from recordhub.external.persistence.file_state import FileStateStore
from recordhub.internal.notification import DeliveryResult
from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.prompt import GenerationOutcome
from recordhub.internal.worklog import CloudObject, LogPromptOutput, WorkLog
from recordhub.internal.worklog.policy import WorkLogPolicy
from recordhub.internal.worklog.service import WorkLogReviewService

TARGET = date(2026, 11, 10)


class FixedClock:
    def now(self):
        return datetime(2026, 11, 11, 14, tzinfo=timezone.utc)


class StaticOrganization:
    def __init__(self, organization):
        self.organization = organization

    def get(self):
        return self.organization


class FakeLogs:
    def __init__(self, logs):
        self.logs = logs

    def logs_for_date(self, target_date, organization):
        return list(self.logs), {}

    def logs_in_window(self, start, end, organization):
        return list(self.logs), {}

    def backfill_full_logs(self, logs):
        return None

    def write_final_evaluations(self, snapshot):
        return {}, {}


class FakeEvaluations:
    def publish_ai(self, snapshot):
        return {
            log_id: (f"record-{log_id}", f"evaluation-{log_id}")
            for log_id in snapshot.ai_evaluations
        }, {}

    def human_candidates(self, snapshot):
        return [], {}


class FakeRoster:
    def exists(self, target_date):
        return True

    def save(self, snapshot):
        return None

    def load_organization(self, target_date):
        return None


class FakePrompts:
    def builtin(self, code):
        return "prompt"

    def resolve(self, code, user_id):
        return None


class FakeGenerator:
    def execute(self, **kwargs):
        return LogPromptOutput(positive="肯定", improvement="改进")

    def execute_batch(self, requests):
        return [
            GenerationOutcome(
                key=request.key,
                output=LogPromptOutput(positive="肯定", improvement="改进"),
            )
            for request in requests
        ]


class FakeDocuments:
    def publish(self, specs, existing):
        return {
            spec.key: CloudObject(
                business_key=spec.key,
                token=f"token-{spec.key}",
                url=f"https://docs.example.invalid/{spec.key}",
                content_written=True,
            )
            for spec in specs
        }, {}


class EmptyStore:
    def publish(self, snapshot, objects):
        return {}


class EmptyStatistics:
    def publish(self, target_date, organization, logs):
        return {"status": "complete", "issues": {}, "expected": 0, "written": 0}

    def issues(self, target_date):
        return {}


class FakeNotifications:
    def send(self, request, context):
        return DeliveryResult(key=request.key, status="sent", message_id="message")


class RecordingNotifications:
    def __init__(self):
        self.requests = []

    def send(self, request, context):
        self.requests.append(request)
        return DeliveryResult(key=request.key, status="sent", message_id="message")


def log():
    return WorkLog(
        log_id="L1",
        submitted_at=datetime(2026, 11, 10, 4, tzinfo=timezone.utc),
        person_id="J1",
        progress="进展",
        difficulties="困难",
        reflection="反思",
    )


def organization(minister_wecom_userid="wm"):
    return Organization(
        persons=[
            Person(
                person_id="M1",
                name="部长",
                role="部长",
                department_id="D1",
                wecom_account="corp-b",
                wecom_userid=minister_wecom_userid,
            ),
            Person(
                person_id="B1",
                name="骨干",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
                wecom_userid="wb",
            ),
            Person(
                person_id="J1",
                name="基层",
                role="基层学生",
                department_id="D1",
                leader_id="B1",
            ),
        ],
        departments=[Department(department_id="D1", name="部门", minister_id="M1")],
        team_leader_id="M1",
    )


def build_service(root, people, notifications):
    return WorkLogReviewService(
        clock=FixedClock(),
        organization=StaticOrganization(people),
        logs=FakeLogs([log()]),
        state=FileStateStore(root),
        evaluations=FakeEvaluations(),
        roster=FakeRoster(),
        prompts=FakePrompts(),
        generator=FakeGenerator(),
        documents=FakeDocuments(),
        reports=EmptyStore(),
        statistics=EmptyStatistics(),
        submissions=None,
        notifications=notifications,
        policy=WorkLogPolicy(
            auto_advance_at="21:50",
        ),
    )


class WorkLogReviewServiceTests(unittest.TestCase):
    def test_start_builds_snapshot_and_completes_documents(self):
        with tempfile.TemporaryDirectory() as root:
            service = build_service(root, organization(), FakeNotifications())
            run = service.start(TARGET)
            snapshot = service.state.load_snapshot(TARGET)
        self.assertEqual(run.status, "COMPLETED")
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.ai_evaluations["L1"].positive_ai, "肯定")
        self.assertIn("2026-11-10:TEAM", snapshot.cloud_objects)


class NotificationAddressTests(unittest.TestCase):
    def test_report_notification_is_addressed_to_the_wecom_account(self):
        notifications = RecordingNotifications()
        with tempfile.TemporaryDirectory() as root:
            service = build_service(root, organization(), notifications)
            service.start(TARGET)
            result = service.send_notifications(TARGET, "report")
        self.assertEqual(["sent", "sent"], [item["status"] for item in result["messages"]])
        self.assertEqual(
            {("corp-b", "wm")},
            {(item.receive_account, item.receive_id) for item in notifications.requests},
        )

    def test_review_notification_is_addressed_to_the_wecom_userid(self):
        notifications = RecordingNotifications()
        with tempfile.TemporaryDirectory() as root:
            service = build_service(root, organization(), notifications)
            service.start(TARGET)
            result = service.send_notifications(TARGET, "review")
        self.assertEqual(["sent"], [item["status"] for item in result["messages"]])
        self.assertEqual(["2026-11-10:REVIEW:B1:backbone"], [item.key for item in notifications.requests])
        self.assertEqual(
            ("default", "wb"),
            (notifications.requests[0].receive_account, notifications.requests[0].receive_id),
        )

    def test_recipient_without_wecom_userid_is_reported_and_not_sent(self):
        notifications = RecordingNotifications()
        with tempfile.TemporaryDirectory() as root:
            service = build_service(
                root, organization(minister_wecom_userid=None), notifications
            )
            service.start(TARGET)
            result = service.send_notifications(TARGET, "report")
            snapshot = service.state.load_snapshot(TARGET)
        self.assertEqual([], notifications.requests)
        self.assertEqual({"failed"}, {item["status"] for item in result["messages"]})
        self.assertEqual(
            {"missing_wecom_userid"}, {item["reason"] for item in result["messages"]}
        )
        self.assertTrue(
            any(key.endswith(":missing-wecom-userid") for key in snapshot.issues)
        )


if __name__ == "__main__":
    unittest.main()
