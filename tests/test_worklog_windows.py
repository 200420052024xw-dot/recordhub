from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from recordhub.composition.schedules import load_schedule_config
from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.organization import Department, Organization, Person
from recordhub.internal.worklog import (
    AiEvaluationState,
    DailySnapshot,
    LogEvaluationState,
    UnitStatus,
    WorkLog,
)
from recordhub.internal.worklog.review import (
    PendingReviews,
    ReviewPolicy,
    SubmitReview,
    WorkLogReviewService,
)
from recordhub.internal.worklog.submission import (
    SubmissionPolicy,
    WorkLogSubmissionService,
)
from recordhub.internal.worklog.units import unit_key

DAY = date(2026, 11, 11)


def at(clock: str) -> datetime:
    """上海时间 2026-11-11 的 HH:MM。"""
    hour, minute = (int(part) for part in clock.split(":", 1))
    return datetime(2026, 11, 11, hour, minute, tzinfo=SHANGHAI)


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


class EmptyDrafts:
    def pending_drafts(self, kind):
        return []


class EmptyConfirmations:
    def supports(self, kind):
        return False

    def upsert(self, write, *, cutoff):
        return False


class MemoryHumanStore:
    def upsert(self, write, *, cutoff):
        return True


def build_organization():
    return Organization(
        persons=[
            Person(
                person_id="J1",
                name="林晓",
                role="基层学生",
                department_id="D1",
                leader_id="B1",
            ),
            Person(
                person_id="B1",
                name="周宁",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
            ),
        ],
        departments=[Department(department_id="D1", name="技术部", minister_id="B1")],
    )


def build_snapshot(organization):
    submitted_at = datetime(2026, 11, 10, 4, tzinfo=timezone.utc)
    return DailySnapshot(
        workflow_run_id="R",
        target_date=date(2026, 11, 10),
        organization=organization,
        logs=[WorkLog(log_id="L1", submitted_at=submitted_at, person_id="J1", progress="进展")],
        submission_status={},
        ai_evaluations={
            "L1": AiEvaluationState(
                log_id="L1",
                status=UnitStatus.WAITING_CONFIRMATION,
                positive_ai="AI肯定",
                improvement_ai="AI改进",
            )
        },
        evaluation_units={
            unit_key("L1", "B1"): LogEvaluationState(
                log_id="L1",
                person_id="J1",
                evaluator_id="B1",
                department_ids=["D1"],
                status=UnitStatus.WAITING_CONFIRMATION,
            )
        },
        created_at=submitted_at,
        updated_at=submitted_at,
    )


def build_review_service(moment, *, inbox=None, policy=None):
    organization = build_organization()
    return WorkLogReviewService(
        clock=FixedClock(moment),
        organization=StaticOrganization(organization),
        snapshots=StaticSnapshots(build_snapshot(organization)),
        inbox=inbox or MemoryInbox(),
        human_evaluations=MemoryHumanStore(),
        report_drafts=EmptyDrafts(),
        report_confirmations=EmptyConfirmations(),
        policy=policy or ReviewPolicy(closes_at="22:30", opens_at="07:00"),
    )


def build_submission_service(opens="00:00", closes="23:59"):
    return WorkLogSubmissionService(
        clock=FixedClock(at("12:00")),
        organization=StaticOrganization(Organization(persons=[], departments=[])),
        inbox=None,
        writer=None,
        reminders=None,
        policy=SubmissionPolicy(
            submit_opens_at=opens,
            submit_closes_at=closes,
            archive_at="01:00",
        ),
    )


class ReviewWindowTests(unittest.TestCase):
    def test_window_reports_three_states(self):
        service = build_review_service(at("12:00"))
        self.assertEqual(service.window(at("06:59"))["state"], "before")
        self.assertEqual(service.window(at("07:00"))["state"], "open")
        self.assertEqual(service.window(at("22:29"))["state"], "open")
        self.assertEqual(service.window(at("22:30"))["state"], "closed")

    def test_pending_is_closed_before_opening(self):
        result = build_review_service(at("06:00")).pending(
            PendingReviews(person_id="B1", kind="log")
        )
        self.assertEqual(result["code"], "CLOSED")
        self.assertEqual(result["opens_at"], "2026-11-11T07:00:00+08:00")
        self.assertNotIn("items", result)

    def test_pending_is_closed_after_the_deadline(self):
        result = build_review_service(at("23:00")).pending(
            PendingReviews(person_id="B1", kind="log")
        )
        self.assertEqual(result["code"], "CLOSED")
        self.assertEqual(result["deadline_at"], "2026-11-11T22:30:00+08:00")

    def test_include_closed_still_lists_the_queue(self):
        for clock, state in (("06:00", "before"), ("23:00", "closed")):
            with self.subTest(clock=clock):
                result = build_review_service(at(clock)).pending(
                    PendingReviews(person_id="B1", kind="log", include_closed=True)
                )
                self.assertEqual(result["code"], "OK")
                self.assertEqual(result["window"]["state"], state)
                self.assertEqual(len(result["items"]), 1)

    def test_submit_is_refused_outside_the_window(self):
        item_id = unit_key("L1", "B1")
        for clock in ("06:00", "23:00"):
            with self.subTest(clock=clock):
                service = build_review_service(at(clock))
                result = service.submit(
                    SubmitReview(person_id="B1", item_id=item_id, decision="accept")
                )
                self.assertEqual(result["code"], "CLOSED")
                self.assertEqual(service.inbox.records, [])

    def test_submit_is_accepted_inside_the_window(self):
        service = build_review_service(at("12:00"))
        result = service.submit(
            SubmitReview(person_id="B1", item_id=unit_key("L1", "B1"), decision="accept")
        )
        self.assertEqual(result["code"], "OK")
        self.assertEqual(len(service.inbox.records), 1)

    def test_submitted_returns_only_this_reviewer_today(self):
        item_id = unit_key("L1", "B1")
        inbox = MemoryInbox(
            {
                "log": [
                    {
                        "reviewer_id": "B1",
                        "reviewer_name": "周宁",
                        "target_date": DAY.isoformat(),
                        "items": {item_id: {"decision": "accept"}},
                    },
                    {
                        "reviewer_id": "B1",
                        "reviewer_name": "周宁",
                        "target_date": "2026-11-10",
                        "items": {"OLD": {"decision": "accept"}},
                    },
                    {
                        "reviewer_id": "M1",
                        "reviewer_name": "陈禾",
                        "target_date": DAY.isoformat(),
                        "items": {"OTHER": {"decision": "accept"}},
                    },
                ]
            }
        )
        submitted = build_review_service(at("12:00"), inbox=inbox).submitted(
            "B1", "log", DAY
        )
        self.assertEqual(list(submitted), [item_id])
        self.assertEqual(submitted[item_id]["decision"], "accept")

    def test_default_policy_still_opens_at_midnight(self):
        service = build_review_service(
            at("00:30"), policy=ReviewPolicy(closes_at="21:40")
        )
        self.assertEqual(service.window(at("00:30"))["state"], "open")


class SubmissionWindowTests(unittest.TestCase):
    def test_whole_day_is_open(self):
        service = build_submission_service()
        for clock in ("00:00", "12:00", "23:59"):
            with self.subTest(clock=clock):
                self.assertEqual(service.submit_window(at(clock))["state"], "open")

    def test_last_second_of_the_closing_minute_is_open(self):
        moment = datetime(2026, 11, 11, 23, 59, 59, tzinfo=SHANGHAI)
        self.assertEqual(build_submission_service().submit_window(moment)["state"], "open")

    def test_next_day_opens_again(self):
        moment = datetime(2026, 11, 12, 0, 0, tzinfo=SHANGHAI)
        window = build_submission_service().submit_window(moment)
        self.assertEqual(window["state"], "open")
        self.assertEqual(window["next_open_at"], "2026-11-12T00:00:00+08:00")

    def test_before_opening_waits_for_today(self):
        window = build_submission_service(opens="01:00").submit_window(at("00:30"))
        self.assertEqual(window["state"], "closed")
        self.assertEqual(window["next_open_at"], "2026-11-11T01:00:00+08:00")

    def test_window_reports_the_configured_clock_times(self):
        window = build_submission_service().submit_window(at("12:00"))
        self.assertEqual(window["opens_at"], "00:00")
        self.assertEqual(window["closes_at"], "23:59")


class ScheduleValidationTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schedules.toml"
            path.write_text(text, encoding="utf-8")
            return load_schedule_config(path)

    def test_opens_at_is_accepted(self):
        config = self.load(
            'timezone = "Asia/Shanghai"\n'
            "[workflows.workbuddy_review]\n"
            'schedule_type = "daily"\n'
            'time = "22:30"\n'
            'opens_at = "07:00"\n'
        )
        self.assertEqual(config.workflows["workbuddy_review"].options["opens_at"], "07:00")

    def test_invalid_opens_at_is_rejected(self):
        with self.assertRaises(ValueError):
            self.load(
                'timezone = "Asia/Shanghai"\n'
                "[workflows.workbuddy_review]\n"
                'schedule_type = "daily"\n'
                'time = "22:30"\n'
                'opens_at = "7:00"\n'
            )

    def test_opens_at_must_be_earlier_than_time(self):
        with self.assertRaises(ValueError):
            self.load(
                'timezone = "Asia/Shanghai"\n'
                "[workflows.workbuddy_review]\n"
                'schedule_type = "daily"\n'
                'time = "22:30"\n'
                'opens_at = "22:30"\n'
            )

    def test_repository_configuration_uses_the_new_windows(self):
        config = load_schedule_config(
            Path(__file__).resolve().parents[1] / "config" / "schedules.toml"
        )
        review = config.workflows["workbuddy_review"]
        self.assertEqual(review.time, "22:30")
        self.assertEqual(review.options["opens_at"], "07:00")
        reminder = config.workflows["daily_log_reminder"]
        self.assertEqual(reminder.options["submit_opens_at"], "00:00")
        self.assertEqual(reminder.options["submit_closes_at"], "23:59")
        daily = config.workflows["workflow1_daily"]
        # 自动定稿闸门 = 审核截止时间；定稿链在截止后立即启动。
        self.assertEqual(daily.options["auto_advance_at"], "22:30")
        self.assertEqual(daily.options["finalize_at"], "22:35")
        self.assertEqual(daily.options["report_notify_at"], "22:50")
        self.assertEqual(
            config.workflows["s04_progress"].options["confirmation_time"], "22:30"
        )
        self.assertEqual(
            config.workflows["s05_people_suggestions"].options["confirmation_time"],
            "22:30",
        )


if __name__ == "__main__":
    unittest.main()
