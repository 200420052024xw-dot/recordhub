from __future__ import annotations

import unittest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from recordhub.external.api.app import create_app
from recordhub.external.web.session import COOKIE_NAME, issue
from recordhub.internal.organization import Person
from recordhub.internal.worklog.submission import SubmissionResult

SECRET = "secret"
DEFAULT_TODAY = {"date": "2026-11-11"}
PERSON = Person(
    person_id="P1",
    name="李昂",
    role="基层学生",
    department_id="D1",
    leader_id="B1",
    mobile="13800001024",
)


class FakeSettings:
    admin_token = "admin"
    workbuddy_token = "workbuddy"
    ops_token = "ops"
    ops_password = "opspw"
    confirmation_webhook_token = "webhook"
    web_session_secret = SECRET


class FakeSignIn:
    def __init__(self, person=PERSON):
        self.person = person
        self.calls = []

    def sign_in(self, name, code):
        self.calls.append((name, code))
        return self.person


class FakeToday:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def today(self, person_id):
        self.calls.append(person_id)
        return self.payload


class FakeSubmissions:
    def __init__(self, code="OK"):
        self.code = code
        self.requests = []

    def submit(self, request):
        self.requests.append(request)
        return SubmissionResult(
            code=self.code,
            person_id=request.person_id,
            log_date="2026-11-11",
        )


class FakeReviews:
    def __init__(self, code="OK"):
        self.code = code
        self.requests = []

    def submit(self, request):
        self.requests.append(request)
        return {"code": self.code, "item_id": request.item_id, "received": True}


class FakeApplication:
    def __init__(
        self,
        *,
        person=PERSON,
        today=DEFAULT_TODAY,
        submit_code="OK",
        review_code="OK",
    ):
        self.settings = FakeSettings()
        self.web = SimpleNamespace(sign_in=FakeSignIn(person), today=FakeToday(today))
        self.submissions = FakeSubmissions(submit_code)
        self.reviews = FakeReviews(review_code)

    def start_background(self):
        return None

    def stop_background(self):
        return None


class WebApiTests(unittest.TestCase):
    def setUp(self):
        self.application = FakeApplication()
        self.client = TestClient(create_app(self.application))

    def sign_in(self):
        response = self.client.post(
            "/api/v1/web/session", json={"name": "李昂", "code": "1024"}
        )
        self.assertEqual(response.status_code, 200)
        return response

    def test_sign_in_sets_an_http_only_cookie(self):
        response = self.sign_in()
        self.assertEqual(response.json()["person_id"], "P1")
        self.assertEqual(self.application.web.sign_in.calls, [("李昂", "1024")])
        cookie = response.headers["set-cookie"]
        self.assertIn(f"{COOKIE_NAME}=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=lax", cookie.replace("samesite", "SameSite"))

    def test_sign_in_rejects_wrong_credentials(self):
        application = FakeApplication(person=None)
        client = TestClient(create_app(application))
        response = client.post(
            "/api/v1/web/session", json={"name": "李昂", "code": "9999"}
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["message"], "invalid_credentials")
        self.assertNotIn(COOKIE_NAME, response.cookies)

    def test_sign_in_requires_four_digits(self):
        response = self.client.post(
            "/api/v1/web/session", json={"name": "李昂", "code": "12"}
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "validation_error")

    def test_today_requires_a_session(self):
        response = self.client.get("/api/v1/web/today")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"]["message"], "unauthorized")

    def test_today_rejects_a_tampered_cookie(self):
        self.client.cookies.set(COOKIE_NAME, "abc.def")
        response = self.client.get("/api/v1/web/today")
        self.assertEqual(response.status_code, 401)

    def test_today_uses_the_session_person(self):
        self.sign_in()
        response = self.client.get("/api/v1/web/today")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["date"], "2026-11-11")
        self.assertEqual(self.application.web.today.calls, ["P1"])

    def test_today_rejects_a_person_who_left(self):
        application = FakeApplication(today=None)
        client = TestClient(create_app(application))
        client.cookies.set(COOKIE_NAME, issue("P1", SECRET))
        response = client.get("/api/v1/web/today")
        self.assertEqual(response.status_code, 401)

    def test_submit_work_log_takes_the_person_from_the_session(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/work-logs",
            json={"progress": "联调完成", "reflection": "先读源码"},
        )
        self.assertEqual(response.status_code, 200)
        request = self.application.submissions.requests[0]
        self.assertEqual(request.person_id, "P1")
        self.assertEqual(request.progress, "联调完成")
        self.assertEqual(request.reflection, "先读源码")
        self.assertEqual(request.difficulties, "")

    def test_submit_work_log_forwards_three_departments_as_one_request(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/work-logs",
            json={"progress": "部门共同进展", "department_ids": ["D1", "D2", "D3"]},
        )
        self.assertEqual(response.status_code, 200)
        requests = self.application.submissions.requests
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].department_ids, ["D1", "D2", "D3"])
        self.assertTrue(requests[0].require_department_selection)

    def test_submit_work_log_forwards_three_departments_as_one_request(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/work-logs",
            json={"progress": "部门共同进展", "department_ids": ["D1", "D2", "D3"]},
        )
        self.assertEqual(response.status_code, 200)
        requests = self.application.submissions.requests
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].department_ids, ["D1", "D2", "D3"])
        self.assertTrue(requests[0].require_department_selection)

    def test_submit_work_log_refuses_a_person_id_in_the_body(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/work-logs",
            json={"person_id": "P2", "progress": "冒名提交"},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.application.submissions.requests, [])

    def test_submit_work_log_maps_business_codes(self):
        for code, status in (
            ("CLOSED", 409),
            ("EMPTY_CONTENT", 400),
            ("ROLE_NOT_SUPPORTED", 403),
            ("PERSON_ID_UNKNOWN", 404),
        ):
            with self.subTest(code=code):
                client = TestClient(create_app(FakeApplication(submit_code=code)))
                client.cookies.set(COOKIE_NAME, issue("P1", SECRET))
                response = client.post(
                    "/api/v1/web/work-logs", json={"progress": "联调完成"}
                )
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["message"], code)

    def test_submit_review_accept_sends_no_edits(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/reviews",
            json={"item_id": "L1:B1", "decision": "accept"},
        )
        self.assertEqual(response.status_code, 200)
        request = self.application.reviews.requests[0]
        self.assertEqual(request.person_id, "P1")
        self.assertEqual(request.decision, "accept")
        self.assertIsNone(request.edited)

    def test_submit_review_edit_sends_the_edited_text(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/reviews",
            json={
                "item_id": "L1:B1",
                "decision": "edit",
                "positive": "改后的肯定",
                "improvement": "改后的改进",
            },
        )
        self.assertEqual(response.status_code, 200)
        edited = self.application.reviews.requests[0].edited
        self.assertEqual(edited.positive, "改后的肯定")
        self.assertEqual(edited.improvement, "改后的改进")
        self.assertIsNone(edited.sections)

    def test_submit_review_edit_sends_report_sections(self):
        self.sign_in()
        response = self.client.post(
            "/api/v1/web/reviews",
            json={
                "item_id": "T1:D1",
                "decision": "edit",
                "sections": [{"label": "阶段工作进展", "text": "改后的阶段小结"}],
            },
        )
        self.assertEqual(response.status_code, 200)
        edited = self.application.reviews.requests[0].edited
        self.assertEqual(edited.sections[0].label, "阶段工作进展")
        self.assertEqual(edited.sections[0].text, "改后的阶段小结")

    def test_submit_review_maps_business_codes(self):
        for code, status in (
            ("CLOSED", 409),
            ("EMPTY_EDITED", 400),
            ("NOT_YOURS", 403),
            ("ITEM_NOT_FOUND", 404),
        ):
            with self.subTest(code=code):
                client = TestClient(create_app(FakeApplication(review_code=code)))
                client.cookies.set(COOKIE_NAME, issue("P1", SECRET))
                response = client.post(
                    "/api/v1/web/reviews",
                    json={"item_id": "L1:B1", "decision": "accept"},
                )
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["error"]["message"], code)

    def test_sign_out_clears_the_cookie(self):
        self.sign_in()
        response = self.client.delete("/api/v1/web/session")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/v1/web/today").status_code, 401)

    def test_web_endpoints_are_closed_without_a_secret(self):
        application = FakeApplication()
        application.settings = SimpleNamespace(
            web_session_secret="",
            admin_token="admin",
            workbuddy_token="workbuddy",
            ops_token="ops",
            ops_password="opspw",
        )
        client = TestClient(create_app(application))
        response = client.post(
            "/api/v1/web/session", json={"name": "李昂", "code": "1024"}
        )
        self.assertEqual(response.status_code, 503)

    def test_index_and_assets_are_served(self):
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn("RecordHub", index.text)
        self.assertEqual(self.client.get("/static/js/main.js").status_code, 200)
        self.assertEqual(self.client.get("/static/css/app.css").status_code, 200)


if __name__ == "__main__":
    unittest.main()
