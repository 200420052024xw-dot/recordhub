from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from recordhub.external.api.app import create_app
from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.worklog import WorkLogRun
from recordhub.internal.worklog.submission import SubmissionResult

WORKBUDDY = {"Authorization": "Bearer workbuddy"}
ADMIN = {"Authorization": "Bearer admin"}


class FakeSettings:
    admin_token = "admin"
    workbuddy_token = "workbuddy"


class StaticOrganization:
    """只读组织目录：identify 需要一个真实的组织快照。"""

    def __init__(self, organization: Organization) -> None:
        self.organization = organization
        self.added_persons: list[Person] = []

    def get(self) -> Organization:
        return self.organization

    def refresh(self) -> Organization:
        return self.organization

    def add_person(self, person: Person) -> Organization:
        self.added_persons.append(person)
        return self.organization


def build_organization(*, active: bool = True) -> Organization:
    return Organization(
        persons=[
            Person(
                person_id="P001",
                name="王小明",
                role="基层学生",
                department_id="D01",
                leader_id="B001",
                mobile="13812345678",
                active=active,
            )
        ],
        departments=[
            Department(department_id="D01", name="技术部", minister_id="M001"),
        ],
    )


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


class FakeSubmissions:
    def __init__(self):
        self.requests = []
        self.code = "OK"

    def submit(self, request):
        self.requests.append(request)
        return SubmissionResult(
            code=self.code,
            person_id=request.person_id,
            name="王小明",
            role="基层学生",
            submitted_department_ids=list(request.department_ids or ["D01"]),
            not_covered=[],
            log_date="2026-12-06",
        )

    def submit_window(self):
        return {
            "state": "open",
            "opens_at": "08:00",
            "closes_at": "23:59",
            "next_open_at": "2026-12-07T08:00:00+08:00",
        }


class FakeReviews:
    def __init__(self):
        self.requests = []
        self.pending_requests = []
        self.window_state = {
            "state": "open",
            "opens_at": "2026-12-06T00:00:00+08:00",
            "deadline_at": "2026-12-06T22:00:00+08:00",
        }
        self.pending_result = {
            "code": "OK",
            "window": self.window_state,
            "deadlines": [
                {
                    "kind": "log_evaluation",
                    "count": 1,
                    "deadline_at": "2026-12-06T22:00:00+08:00",
                }
            ],
            "items": [{"item_id": "L1:B001", "kind": "log_evaluation"}],
            "next_offset": None,
        }

    def pending(self, request):
        self.pending_requests.append(request)
        return dict(self.pending_result)

    def submit(self, request):
        self.requests.append(request)
        return {"code": "OK", "item_id": request.item_id, "received": True}

    def window(self):
        return self.window_state


class FakeQueries:
    def __init__(self):
        self.requests = []
        self.result = {
            "code": "OK",
            "range": {"from": "2026-12-01", "to": "2026-12-06"},
            "summary": {"persons": 1, "days": 6, "submitted": 2, "missing": 4},
            "roster": [
                {
                    "person_id": "P001",
                    "name": "王小明",
                    "role": "基层学生",
                    "department_name": "技术部",
                }
            ],
            "items": [{"item_id": "L1", "date": "2026-12-05"}],
            "next_offset": None,
        }

    def query(self, request):
        self.requests.append(request)
        return dict(self.result)


class FakeApplication:
    def __init__(self, *, organization: Organization | None = None):
        self.settings = FakeSettings()
        self.worklogs = FakeWorkLogs()
        self.state = SimpleNamespace(load_snapshot=lambda target_date: None)
        self.organization = StaticOrganization(organization or build_organization())
        self.submissions = FakeSubmissions()
        self.reviews = FakeReviews()
        self.queries = FakeQueries()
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
            headers=ADMIN,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["target_date"], "2026-11-11")

    def test_add_person_needs_no_notification_account(self):
        response = self.client.post(
            "/api/v1/admin/organization/persons",
            headers=ADMIN,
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
        self.assertIsNone(self.application.organization.added_persons[0].notify_target())

    def test_add_person_rejects_the_removed_feishu_open_id(self):
        response = self.client.post(
            "/api/v1/admin/organization/persons",
            headers=ADMIN,
            json={
                "person_id": "P1",
                "name": "张三",
                "role": "基层学生",
                "open_id": "ou_x",
            },
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_validation_errors_use_standard_envelope(self):
        response = self.client.post(
            "/api/v1/workbuddy/logs",
            headers=WORKBUDDY,
            json={"name": "王小明"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")


class WorkBuddyRouteTests(unittest.TestCase):
    def setUp(self):
        self.application = FakeApplication()
        self.client = TestClient(create_app(self.application))

    def test_verify_identifies_person_and_reports_capabilities(self):
        response = self.client.post(
            "/api/v1/workbuddy/verify",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["person_id"], "P001")
        self.assertEqual(payload["name"], "王小明")
        self.assertTrue(payload["can_submit"])
        self.assertTrue(payload["can_review"])
        self.assertTrue(payload["can_query"])
        self.assertEqual(payload["query_scope"], "self")
        self.assertEqual(
            payload["submittable_departments"],
            [{"department_id": "D01", "department_name": "技术部", "role": "基层学生"}],
        )
        self.assertEqual(payload["submit_window"]["state"], "open")
        self.assertEqual(payload["review_window"]["state"], "open")
        # 待审快照只加载一次。
        self.assertEqual(len(self.application.reviews.pending_requests), 1)
        request = self.application.reviews.pending_requests[0]
        self.assertEqual(request.person_id, "P001")
        self.assertEqual(request.kind, "log")
        self.assertTrue(request.include_closed)

    def test_verify_reports_no_review_when_nothing_is_pending(self):
        self.application.reviews.pending_result = {
            "code": "OK",
            "window": self.application.reviews.window_state,
            "deadlines": [],
            "items": [],
        }
        response = self.client.post(
            "/api/v1/workbuddy/verify",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["can_review"])

    def test_verify_rejects_wrong_token(self):
        response = self.client.post(
            "/api/v1/workbuddy/verify",
            json={"name": "王小明", "code": "5678"},
        )
        self.assertEqual(response.status_code, 401)

    def test_verify_unknown_person_is_404(self):
        response = self.client.post(
            "/api/v1/workbuddy/verify",
            headers=WORKBUDDY,
            json={"name": "李四", "code": "5678"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["message"], "NO_PERSON")

    def test_verify_conflict_identity_is_400(self):
        response = self.client.post(
            "/api/v1/workbuddy/verify",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "9999"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["message"], "IDENTITY_CONFLICT")

    def test_verify_accepts_padded_name_and_code(self):
        response = self.client.post(
            "/api/v1/workbuddy/verify",
            headers=WORKBUDDY,
            json={"name": " 王小明 ", "code": " 5678 "},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["person_id"], "P001")

    def test_verify_of_an_inactive_person_is_404(self):
        application = FakeApplication(organization=build_organization(active=False))
        client = TestClient(create_app(application))
        response = client.post(
            "/api/v1/workbuddy/verify",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["message"], "NO_PERSON")

    def test_submit_requires_identity_then_forwards(self):
        response = self.client.post(
            "/api/v1/workbuddy/work-logs",
            headers=WORKBUDDY,
            json={
                "name": "王小明",
                "code": "5678",
                "department_ids": ["D01"],
                "progress": "联调完成",
                "difficulties": "接口联调",
                "reflection": "先读源码",
                "other": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["submitted_department_ids"], ["D01"])
        request = self.application.submissions.requests[0]
        self.assertEqual(request.person_id, "P001")
        self.assertEqual(request.department_ids, ["D01"])
        self.assertEqual(request.progress, "联调完成")
        self.assertEqual(request.difficulties, "接口联调")
        self.assertEqual(request.reflection, "先读源码")

    def test_submit_without_identity_is_404(self):
        response = self.client.post(
            "/api/v1/workbuddy/work-logs",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "9999", "progress": "联调完成"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.application.submissions.requests, [])

    def test_pending_reviews_returns_window_and_items(self):
        response = self.client.post(
            "/api/v1/workbuddy/reviews/pending",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678"},
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["window"]["state"], "open")
        self.assertEqual(payload["items"][0]["item_id"], "L1:B001")
        self.assertEqual(len(payload["deadlines"]), 1)
        request = self.application.reviews.pending_requests[0]
        self.assertEqual(request.person_id, "P001")
        self.assertEqual(request.kind, "log")
        self.assertTrue(request.include_closed)
        self.assertEqual(request.page_size, 10_000)

    def test_bot_review_submit_forwards_resolved_person(self):
        response = self.client.post(
            "/api/v1/workbuddy/reviews",
            headers=WORKBUDDY,
            json={
                "name": "王小明",
                "code": "5678",
                "item_id": "L1:B001",
                "decision": "accept",
            },
        )
        self.assertEqual(response.status_code, 200)
        request = self.application.reviews.requests[0]
        self.assertEqual(request.person_id, "P001")
        self.assertEqual(request.item_id, "L1:B001")
        self.assertEqual(request.decision, "accept")
        self.assertIsNone(request.edited)

    def test_logs_query_forwards_target_range_offset(self):
        response = self.client.post(
            "/api/v1/workbuddy/logs",
            headers=WORKBUDDY,
            json={
                "name": "王小明",
                "code": "5678",
                "target": {"type": "self"},
                "range": {"shortcut": "this_week"},
                "offset": 2,
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["range"], {"from": "2026-12-01", "to": "2026-12-06"})
        self.assertEqual(payload["summary"]["submitted"], 2)
        self.assertEqual(payload["roster"][0]["person_id"], "P001")
        self.assertEqual(len(payload["items"]), 1)
        self.assertIsNone(payload["next_offset"])
        request = self.application.queries.requests[0]
        self.assertEqual(request.person_id, "P001")
        self.assertEqual(request.target.type, "self")
        self.assertEqual(request.range.shortcut, "this_week")
        self.assertEqual(request.offset, 2)

    def test_logs_without_identity_is_404(self):
        response = self.client.post(
            "/api/v1/workbuddy/logs",
            headers=WORKBUDDY,
            json={"name": "李四", "code": "5678", "range": {"shortcut": "today"}},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["message"], "NO_PERSON")
        self.assertEqual(self.application.queries.requests, [])

    def test_logs_out_of_scope_is_403(self):
        self.application.queries.result = {"code": "OUT_OF_SCOPE", "person_id": "P001"}
        response = self.client.post(
            "/api/v1/workbuddy/logs",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678", "range": {"shortcut": "today"}},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["message"], "OUT_OF_SCOPE")

    def test_logs_unknown_target_is_404(self):
        self.application.queries.result = {"code": "TARGET_NOT_FOUND", "person_id": "P001"}
        response = self.client.post(
            "/api/v1/workbuddy/logs",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678", "range": {"shortcut": "today"}},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["message"], "TARGET_NOT_FOUND")

    def test_logs_invalid_range_is_400(self):
        self.application.queries.result = {"code": "RANGE_INVALID", "person_id": "P001"}
        response = self.client.post(
            "/api/v1/workbuddy/logs",
            headers=WORKBUDDY,
            json={"name": "王小明", "code": "5678", "range": {"shortcut": "today"}},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["message"], "RANGE_INVALID")

    def test_review_of_an_unknown_item_is_404(self):
        self.application.reviews.submit = lambda request: {
            "code": "ITEM_NOT_FOUND",
            "item_id": request.item_id,
        }
        response = self.client.post(
            "/api/v1/workbuddy/reviews",
            headers=WORKBUDDY,
            json={
                "name": "王小明",
                "code": "5678",
                "item_id": "L1:B001",
                "decision": "accept",
            },
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["message"], "ITEM_NOT_FOUND")

    def test_old_routes_are_gone(self):
        for path in (
            "/api/v1/workbuddy/work-logs/identity",
            "/api/v1/workbuddy/work-logs/previous-evaluation",
            "/api/v1/workbuddy/work-logs/automation-created",
            "/api/v1/workbuddy/queries",
            "/api/v1/workbuddy/queries/identity",
        ):
            with self.subTest(path=path):
                response = self.client.post(path, headers=WORKBUDDY, json={})
                self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
