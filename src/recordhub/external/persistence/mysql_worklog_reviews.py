from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from recordhub.external.persistence.mysql_organization import MySqlConnection
from recordhub.internal.kernel import SHANGHAI, Clock
from recordhub.internal.worklog.models import DailySnapshot, FinalEvaluation, UnitStatus
from recordhub.internal.worklog.rules import HumanEvaluationChoice
from recordhub.internal.worklog.units import unit_key


def utc_naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None)


class MySqlWorklogReviews:
    def __init__(self, connection: MySqlConnection, clock: Clock, opens_at: str) -> None:
        self.connection = connection
        self.clock = clock
        self.opens_at = time.fromisoformat(opens_at)

    def publish_ai(self, snapshot: DailySnapshot) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
        published = {}
        opens = datetime.combine(snapshot.target_date + timedelta(days=1), self.opens_at, SHANGHAI)
        can_publish = self.clock.now() < opens
        with self.connection.transaction() as db, db.cursor() as cursor:
            for unit in sorted(snapshot.evaluation_units.values(), key=lambda row: (row.log_id, row.evaluator_id)):
                cursor.execute(
                    "INSERT INTO worklog_review_task (submission_id, reviewer_id) VALUES (%s,%s) "
                    "ON DUPLICATE KEY UPDATE reviewer_id=worklog_review_task.reviewer_id",
                    (unit.log_id, unit.evaluator_id),
                )
            for log_id, state in sorted(snapshot.ai_evaluations.items()):
                if state.status in {UnitStatus.PENDING, UnitStatus.RUNNING}:
                    continue
                published[log_id] = (log_id, log_id)
                if not can_publish or state.fallback == "failed" or not state.positive_ai or not state.improvement_ai:
                    continue
                stamp = state.ai_evaluated_at or state.evaluated_at or snapshot.updated_at
                cursor.execute(
                    "INSERT INTO worklog_ai_evaluation (submission_id,positive,improvement,generated_at) "
                    "SELECT %s,%s,%s,%s FROM DUAL WHERE NOT EXISTS "
                    "(SELECT 1 FROM worklog_review_submission WHERE submission_id=%s) "
                    "ON DUPLICATE KEY UPDATE generated_at=worklog_ai_evaluation.generated_at",
                    (log_id, state.positive_ai, state.improvement_ai, utc_naive(stamp), log_id),
                )
        return published, {}

    def draft(self, log_id: str) -> tuple[str, str] | None:
        rows = self.connection.query(
            "SELECT positive,improvement FROM worklog_ai_evaluation WHERE submission_id=%s",
            (log_id,),
        )
        return (rows[0]["positive"], rows[0]["improvement"]) if rows else None

    def submit(self, item_id: str, reviewer_id: str, at: datetime, edits: dict) -> str:
        log_id, _, _ = item_id.rpartition(":")
        with self.connection.transaction() as db, db.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM worklog_review_task WHERE submission_id=%s AND reviewer_id=%s FOR UPDATE",
                (log_id, reviewer_id),
            )
            if cursor.fetchone() is None:
                return "NOT_YOURS"
            cursor.execute(
                "SELECT positive,improvement FROM worklog_ai_evaluation WHERE submission_id=%s",
                (log_id,),
            )
            draft = cursor.fetchone()
            positive = edits.get("positive")
            improvement = edits.get("improvement")
            if draft is None and not (positive and improvement):
                return "EMPTY_EDITED"
            if draft is not None:
                positive = positive if positive != draft["positive"] else None
                improvement = improvement if improvement != draft["improvement"] else None
            cursor.execute(
                "INSERT INTO worklog_review_submission "
                "(submission_id,reviewer_id,positive_edit,improvement_edit,submitted_at) "
                "VALUES (%s,%s,%s,%s,%s) AS incoming ON DUPLICATE KEY UPDATE "
                "positive_edit=incoming.positive_edit,improvement_edit=incoming.improvement_edit,"
                "submitted_at=incoming.submitted_at",
                (log_id, reviewer_id, positive, improvement, utc_naive(at)),
            )
        return "OK"

    def _submitted_rows(self, target_date: date, reviewer_id: str | None = None) -> list[dict]:
        sql = (
            "SELECT r.*,s.person_id,a.positive,a.improvement FROM worklog_review_submission r "
            "JOIN worklog_submission s USING (submission_id) "
            "LEFT JOIN worklog_ai_evaluation a USING (submission_id) WHERE s.target_date=%s"
        )
        if reviewer_id is None:
            return self.connection.query(sql, (target_date,))
        return self.connection.query(sql + " AND r.reviewer_id=%s", (target_date, reviewer_id))

    def submitted(self, reviewer_id: str, day: date) -> dict[str, dict]:
        result = {}
        for row in self._submitted_rows(day - timedelta(days=1), reviewer_id):
            edits = {key: row[key + "_edit"] for key in ("positive", "improvement") if row[key + "_edit"] is not None}
            result[unit_key(row["submission_id"], reviewer_id)] = {
                "decision": "edit" if edits else "accept", "edited": edits,
                "received_at": row["submitted_at"].replace(tzinfo=timezone.utc).astimezone(SHANGHAI).isoformat(),
            }
        return result

    def human_candidates(self, snapshot: DailySnapshot) -> tuple[list[tuple[str, HumanEvaluationChoice]], dict[str, str]]:
        candidates = []
        for row in self._submitted_rows(snapshot.target_date):
            log_id, reviewer = row["submission_id"], row["reviewer_id"]
            key = unit_key(log_id, reviewer)
            positive = row["positive_edit"] or row["positive"]
            improvement = row["improvement_edit"] or row["improvement"]
            if key not in snapshot.evaluation_units or not positive or not improvement:
                continue
            candidates.append((key, HumanEvaluationChoice(
                record_id=key, submitted_at=row["submitted_at"].replace(tzinfo=timezone.utc),
                evaluation=FinalEvaluation(person_id=row["person_id"], log_id=log_id,
                    evaluator_id=reviewer, positive=positive, improvement=improvement, source="HUMAN"),
            )))
        return candidates, {}

    def sync_drafts(self, snapshot: DailySnapshot) -> None:
        drafts = self.connection.query(
            "SELECT a.* FROM worklog_ai_evaluation a JOIN worklog_submission s USING (submission_id) "
            "WHERE s.target_date=%s",
            (snapshot.target_date,),
        )
        by_log = {row["submission_id"]: row for row in drafts}
        for log_id, state in snapshot.ai_evaluations.items():
            row = by_log.get(log_id)
            if row is not None:
                state.positive_ai = row["positive"]
                state.improvement_ai = row["improvement"]
                state.ai_evaluated_at = row["generated_at"].replace(tzinfo=timezone.utc)
                state.fallback = ""
            else:
                state.positive_ai = None
                state.improvement_ai = None
                state.fallback = "failed"

    def restore_evaluations(self, snapshot: DailySnapshot) -> None:
        self.sync_drafts(snapshot)
        for state in snapshot.ai_evaluations.values():
            state.status = UnitStatus.CONFIRMED
        for unit in snapshot.evaluation_units.values():
            unit.status = UnitStatus.CONFIRMED
        candidates, _ = self.human_candidates(snapshot)
        for key, choice in candidates:
            unit = snapshot.evaluation_units[key]
            unit.source = "HUMAN"
            unit.positive_final = choice.evaluation.positive
            unit.improvement_final = choice.evaluation.improvement
            unit.confirmed_at = choice.submitted_at
        snapshot.evaluations_published = True

    def supports_human_table(self, table_name: str, table_id: str) -> bool:
        return False
