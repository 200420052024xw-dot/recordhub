from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.periodic_analysis.models import ReportDraft, ReportSection
from recordhub.internal.web import WebTodayService
from recordhub.internal.worklog import (
    AiEvaluationState,
    DailySnapshot,
    LogEvaluationState,
    UnitStatus,
    WorkLog,
    WorkLogSubmission,
)
from recordhub.internal.worklog.models import submission_key
from recordhub.internal.worklog.review import ReviewPolicy, WorkLogReviewService
from recordhub.internal.worklog.units import unit_key

TODAY = date(2026, 11, 11)
NOON = datetime(2026, 11, 11, 4, tzinfo=timezone.utc)  # 上海 12:00
NIGHT = datetime(2026, 11, 11, 15, tzinfo=timezone.utc)  # 上海 23:00


class FixedClock:
    def __init__(self, moment):
        self.moment = moment

    def now(self):
        return self.moment


class StaticOrganization:
    def __init__(self, organization):
        self.organization = organization

    def get(self):
        return self.organization


class StaticSnapshots:
    def __init__(self, snapshot):
        self.snapshot = snapshot

    def load_snapshot(self, target_date):
        return self.snapshot


class MemoryInbox:
    def __init__(self, documents=None):
        self.documents_by_kind = documents or {}
        self.records = []

    def record(self, kind, reviewer_name, *, reviewer_id, target_date, item_id, payload):
        self.records.append((kind, reviewer_id, item_id, payload))

    def documents(self, kind):
        return list(self.documents_by_kind.get(kind, []))

    def discard(self, kind, reviewer_name):
        return None


class StaticDrafts:
    def __init__(self, drafts=None):
        self.drafts = drafts or {}
        self.calls = []

    def pending_drafts(self, kind):
        self.calls.append(kind)
        return list(self.drafts.get(kind, []))


class ForbiddenDrafts:
    def pending_drafts(self, kind):
        raise AssertionError("非部长不应读取报告草稿")


class EmptyConfirmations:
    def supports(self, kind):
        return False

    def upsert(self, write, *, cutoff):
        return False


class MemoryHumanStore:
    def upsert(self, write, *, cutoff):
        return True


class FakeSubmissions:
    def __init__(self, staged=None, window=None):
        self.staged = staged or {}
        self.window = window or {
            "state": "open",
            "opens_at": "00:00",
            "closes_at": "23:59",
            "next_open_at": "2026-11-12T00:00:00+08:00",
        }

    def pending(self, target_date):
        return self.staged

    def submit_window(self, now=None):
        return self.window


def build_organization():
    return Organization(
        persons=[
            Person(
                person_id="J1",
                name="林晓",
                role="基层学生",
                department_id="D1",
                leader_id="B1",
                mobile="13800001001",
            ),
            Person(
                person_id="B1",
                name="周宁",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
                mobile="13800001002",
            ),
            Person(
                person_id="M1",
                name="陈禾",
                role="部长",
                department_id="D1",
                mobile="13800001003",
            ),
        ],
        departments=[Department(department_id="D1", name="技术部", minister_id="M1")],
    )


def build_snapshot(organization):
    submitted_at = datetime(2026, 11, 10, 4, tzinfo=timezone.utc)
    logs = [
        WorkLog(log_id="L1", submitted_at=submitted_at, person_id="J1", progress="联调完成"),
        WorkLog(log_id="L2", submitted_at=submitted_at, person_id="J1", progress="清洗脚本"),
        WorkLog(log_id="L3", submitted_at=submitted_at, person_id="B1", progress="带组联调"),
    ]
    return DailySnapshot(
        workflow_run_id="R",
        target_date=date(2026, 11, 10),
        organization=organization,
        logs=logs,
        submission_status={},
        ai_evaluations={
            "L1": AiEvaluationState(
                log_id="L1",
                status=UnitStatus.WAITING_CONFIRMATION,
                positive_ai="AI肯定1",
                improvement_ai="AI改进1",
            ),
            # AI 没写出来：网页端要按「AI 未生成」处理。
            "L2": AiEvaluationState(
                log_id="L2",
                status=UnitStatus.WAITING_CONFIRMATION,
                fallback="failed",
            ),
            "L3": AiEvaluationState(
                log_id="L3",
                status=UnitStatus.WAITING_CONFIRMATION,
                positive_ai="AI肯定3",
                improvement_ai="AI改进3",
            ),
        },
        evaluation_units={
            unit_key("L1", "B1"): LogEvaluationState(
                log_id="L1",
                person_id="J1",
                evaluator_id="B1",
                department_ids=["D1"],
                status=UnitStatus.WAITING_CONFIRMATION,
            ),
            unit_key("L2", "B1"): LogEvaluationState(
                log_id="L2",
                person_id="J1",
                evaluator_id="B1",
                department_ids=["D1"],
                status=UnitStatus.WAITING_CONFIRMATION,
            ),
            unit_key("L3", "M1"): LogEvaluationState(
                log_id="L3",
                person_id="B1",
                evaluator_id="M1",
                department_ids=["D1"],
                status=UnitStatus.WAITING_CONFIRMATION,
            ),
        },
        created_at=submitted_at,
        updated_at=submitted_at,
    )


def build_service(*, clock=None, inbox=None, drafts=None, staged=None, window=None):
    organization = build_organization()
    clock = clock or FixedClock(NOON)
    reviews = WorkLogReviewService(
        clock=clock,
        organization=StaticOrganization(organization),
        snapshots=StaticSnapshots(build_snapshot(organization)),
        inbox=inbox or MemoryInbox(),
        human_evaluations=MemoryHumanStore(),
        report_drafts=drafts or StaticDrafts(),
        report_confirmations=EmptyConfirmations(),
        policy=ReviewPolicy(closes_at="22:30", opens_at="07:00"),
    )
    return WebTodayService(
        clock=clock,
        organization=StaticOrganization(organization),
        submissions=FakeSubmissions(staged=staged, window=window),
        reviews=reviews,
    )


def staged_submission(department_id=None, progress="今天进展"):
    return WorkLogSubmission(
        submission_id="S1",
        person_id="J1",
        name="林晓",
        role="基层学生",
        department_name="技术部",
        department_id=department_id,
        submitted_at=datetime(2026, 11, 11, 12, 15, tzinfo=timezone.utc),
        target_date=TODAY,
        progress=progress,
    )


def log_document(item_id, payload):
    return {
        "schema_version": 1,
        "kind": "log",
        "reviewer_id": "B1",
        "reviewer_name": "周宁",
        "target_date": TODAY.isoformat(),
        "items": {item_id: payload},
    }


class WebTodayTests(unittest.TestCase):
    def test_basic_student_only_fills_and_never_reads_drafts(self):
        service = build_service(drafts=ForbiddenDrafts())
        payload = service.today("J1")
        self.assertEqual([item["id"] for item in payload["sections"]], ["fill"])
        self.assertIsNone(payload["review"])
        self.assertEqual(payload["stage"]["items"], [])
        self.assertEqual(payload["monthly"]["items"], [])
        self.assertEqual(payload["person"]["name"], "林晓")
        self.assertEqual(payload["person"]["department"], "技术部")

    def test_backbone_sees_review_queue_and_fill(self):
        service = build_service()
        payload = service.today("B1")
        self.assertEqual([item["id"] for item in payload["sections"]], ["review", "fill"])
        self.assertEqual(payload["sections"][0]["count"], 2)
        items = payload["review"]["items"]
        self.assertEqual([item["person"] for item in items], ["林晓", "林晓"])
        self.assertEqual(items[0]["ai"], {"positive": "AI肯定1", "improvement": "AI改进1"})
        self.assertEqual(items[0]["log"]["progress"], "联调完成")
        self.assertIsNone(items[0]["submitted"])

    def test_item_without_ai_is_reported_as_missing(self):
        service = build_service()
        items = service.today("B1")["review"]["items"]
        self.assertIsNone(items[1]["ai"])

    def test_submitted_item_carries_time_and_edited_text(self):
        inbox = MemoryInbox(
            {
                "log": [
                    log_document(
                        unit_key("L1", "B1"),
                        {
                            "decision": "edit",
                            "edited": {"positive": "改后的肯定"},
                            "received_at": "2026-11-11T20:15:00+08:00",
                        },
                    )
                ]
            }
        )
        payload = build_service(inbox=inbox).today("B1")
        submitted = payload["review"]["items"][0]["submitted"]
        self.assertEqual(submitted["at"], "2026-11-11T20:15:00+08:00")
        self.assertEqual(submitted["decision"], "edit")
        self.assertEqual(submitted["positive"], "改后的肯定")
        # 没改的那一栏沿用 AI 原文。
        self.assertEqual(submitted["improvement"], "AI改进1")
        self.assertEqual(payload["sections"][0]["count"], 1)

    def test_minister_sees_reports_and_no_fill(self):
        drafts = StaticDrafts(
            {
                "stage": [
                    ReportDraft(
                        task_id="T1:D1",
                        date=date(2026, 11, 10),
                        name="技术部",
                        owner_id="M1",
                        sections=(ReportSection(label="阶段工作进展", text="阶段草稿"),),
                    )
                ]
            }
        )
        payload = build_service(drafts=drafts).today("M1")
        self.assertEqual([item["id"] for item in payload["sections"]], ["review", "stage"])
        self.assertIsNone(payload["fill"])
        self.assertEqual(payload["stage"]["items"][0]["sections"][0]["label"], "阶段工作进展")
        self.assertEqual(payload["monthly"]["items"], [])

    def test_queue_stays_readable_after_the_deadline(self):
        payload = build_service(clock=FixedClock(NIGHT)).today("B1")
        self.assertEqual(payload["review"]["window"]["state"], "closed")
        self.assertEqual(len(payload["review"]["items"]), 2)

    def test_queue_stays_readable_before_opening(self):
        early = datetime(2026, 11, 10, 22, tzinfo=timezone.utc)  # 上海 06:00
        payload = build_service(clock=FixedClock(early)).today("B1")
        self.assertEqual(payload["review"]["window"]["state"], "before")
        self.assertEqual(len(payload["review"]["items"]), 2)

    def test_fill_shows_today_submission(self):
        merged = staged_submission()
        payload = build_service(staged={submission_key(merged): merged}).today("J1")
        self.assertEqual(payload["fill"]["submission"]["progress"], "今天进展")
        self.assertEqual(
            payload["fill"]["submission"]["submitted_at"], "2026-11-11T20:15:00+08:00"
        )

    def test_fill_prefers_the_merged_submission(self):
        merged = staged_submission(progress="交一份")
        per_department = staged_submission(department_id="D1", progress="分部门")
        payload = build_service(
            staged={
                submission_key(merged): merged,
                submission_key(per_department): per_department,
            }
        ).today("J1")
        self.assertEqual(payload["fill"]["submission"]["progress"], "交一份")

    def test_fill_is_empty_without_submission(self):
        payload = build_service().today("J1")
        self.assertIsNone(payload["fill"]["submission"])
        self.assertEqual(payload["fill"]["window"]["state"], "open")

    def test_unknown_person_has_no_today(self):
        self.assertIsNone(build_service().today("NOBODY"))


if __name__ == "__main__":
    unittest.main()
