from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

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
from recordhub.internal.worklog.units import unit_key


class FixedClock:
    def now(self):
        return datetime(2026, 11, 11, 12, tzinfo=timezone.utc)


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
    def __init__(self):
        self.records = []

    def record(self, kind, reviewer_name, *, reviewer_id, target_date, item_id, payload):
        self.records.append((kind, reviewer_name, reviewer_id, target_date, item_id, payload))

    def documents(self, kind):
        return []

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
    def __init__(self):
        self.writes = []

    def upsert(self, write, *, cutoff):
        self.writes.append(write)
        return True


def fixture():
    organization = Organization(
        persons=[
            Person(
                person_id="B1",
                name="骨干",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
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
    )
    log = WorkLog(
        log_id="L1",
        submitted_at=datetime(2026, 11, 10, 4, tzinfo=timezone.utc),
        person_id="J1",
        progress="进展",
    )
    key = unit_key("L1", "B1")
    snapshot = DailySnapshot(
        workflow_run_id="R",
        target_date=date(2026, 11, 10),
        organization=organization,
        logs=[log],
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
            key: LogEvaluationState(
                log_id="L1",
                person_id="J1",
                evaluator_id="B1",
                department_ids=["D1"],
                status=UnitStatus.WAITING_CONFIRMATION,
                positive_ai="AI肯定",
                improvement_ai="AI改进",
            )
        },
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    return organization, snapshot, key


class ReviewServiceTests(unittest.TestCase):
    def setUp(self):
        organization, snapshot, self.key = fixture()
        self.inbox = MemoryInbox()
        self.human = MemoryHumanStore()
        self.service = WorkLogReviewService(
            clock=FixedClock(),
            organization=StaticOrganization(organization),
            snapshots=StaticSnapshots(snapshot),
            inbox=self.inbox,
            human_evaluations=self.human,
            report_drafts=EmptyDrafts(),
            report_confirmations=EmptyConfirmations(),
            policy=ReviewPolicy(closes_at="21:40"),
        )

    def test_pending_lists_waiting_log_evaluation(self):
        result = self.service.pending(PendingReviews(person_id="B1", kind="log"))
        self.assertEqual(result["code"], "OK")
        self.assertEqual(result["items"][0]["item_id"], self.key)

    def test_submit_records_review_without_finalizing(self):
        result = self.service.submit(
            SubmitReview(person_id="B1", item_id=self.key, decision="accept")
        )
        self.assertEqual(result["code"], "OK")
        self.assertEqual(len(self.inbox.records), 1)
        self.assertEqual(self.human.writes, [])


if __name__ == "__main__":
    unittest.main()
