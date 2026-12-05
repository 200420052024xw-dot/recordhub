from __future__ import annotations

import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from recordhub.external.api.app import create_app
from recordhub.internal.organization import Organization
from recordhub.internal.worklog import WorkLogRun


class FakeSettings:
    admin_token = "admin"
    workbuddy_token = "workbuddy"
    query_token = "query"
    review_token = "review"


class FakeWorkLogs:
    notifications = SimpleNamespace(for_date=lambda target_date: [])

    def start(self, target_date):
        now = datetime.now(timezone.utc)
        return WorkLogRun(
            workflow_run_id="run",
            target_date=target_date,
            status="COMPLETED",
            current_stage="completed",
            started_at=now,
            updated_at=now,
        )


class FakeApplication:
    def __init__(self):
        self.settings = FakeSettings()
        self.worklogs = FakeWorkLogs()
        self.state = SimpleNamespace(load_snapshot=lambda target_date: None)
        self.added_persons = []
        self.organization = SimpleNamespace(
            get=lambda: Organization(persons=[], departments=[]),
            refresh=lambda: Organization(persons=[], departments=[]),
            add_person=self.add_person,
        )

    def add_person(self, person):
        self.added_persons.append(person)
        return Organization(persons=[person], departments=[])
        self.submissions = SimpleNamespace()
        self.queries = SimpleNamespace()
        self.reviews = SimpleNamespace()
        self.periodic = SimpleNamespace(state=SimpleNamespace(load=lambda run_id: None))
        self.started = False
        self.stopped = False

    def start_background(self):
        self.started = True

    def stop_background(self):
        self.stopped = True


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.application = FakeApplication()
        self.client = TestClient(create_app(self.application))

    def test_health_routes(self):
        self.assertEqual(self.client.get("/api/v1/health/live").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/health/ready").json()["status"], "ready")

    def test_admin_requires_token_and_uses_error_envelope(self):
        response = self.client.post("/api/v1/admin/worklogs/2026-11-11/run")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["code"], "http_error")
        self.assertIn("request_id", response.json()["error"])

    def test_admin_worklog_run(self):
        response = self.client.post(
            "/api/v1/admin/worklogs/2026-11-11/run",
            headers={"Authorization": "Bearer admin"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["target_date"], "2026-11-11")

    def test_add_person_needs_no_notification_account(self):
        response = self.client.post(
            "/api/v1/admin/organization/persons",
            headers={"Authorization": "Bearer admin"},
            json={
                "person_id": "P1",
                "name": "张三",
                "role": "基层学生",
                "department_id": "D1",
                "leader_id": "B1",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(1, response.json()["persons"])
        self.assertIsNone(self.application.added_persons[0].notify_target())

    def test_add_person_rejects_the_removed_feishu_open_id(self):
        response = self.client.post(
            "/api/v1/admin/organization/persons",
            headers={"Authorization": "Bearer admin"},
            json={
                "person_id": "P1",
                "name": "张三",
                "role": "基层学生",
                "open_id": "ou_x",
            },
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_invalid_cursor_is_rejected(self):
        response = self.client.post(
            "/api/v1/workbuddy/queries",
            headers={"Authorization": "Bearer query"},
            json={
                "person_id": "P1",
                "mode": "view",
                "range": {"shortcut": "yesterday"},
                "cursor": "bad",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "http_error")

    def test_validation_errors_use_standard_envelope(self):
        response = self.client.post(
            "/api/v1/workbuddy/queries",
            headers={"Authorization": "Bearer query"},
            json={"person_id": "P1"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")


if __name__ == "__main__":
    unittest.main()
