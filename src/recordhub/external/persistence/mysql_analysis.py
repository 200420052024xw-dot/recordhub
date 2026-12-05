from __future__ import annotations

from datetime import date, datetime, timezone

from recordhub.external.persistence.mysql_organization import MySqlConnection
from recordhub.external.persistence.mysql_worklog_reviews import utc_naive
from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.periodic_analysis.models import ConfirmationRecord, CycleRun, ReportDraft, ReportSection
from recordhub.internal.worklog.query import StageRecord


ANALYSIS_ITEMS = {
    "stage": (("S04", "阶段工作进展", "department_stage_progress"),),
    "monthly": (
        ("S05", "降级—奖励—退出—提拔名单", "department_monthly_personnel"),
        ("S06", "idea 清单", "department_monthly_ideas"),
        ("S07", "学生例会重点人员", "department_monthly_meeting_focus"),
    ),
}


class MySqlAnalysisStore:
    def __init__(self, connection: MySqlConnection) -> None:
        self.connection = connection

    def require(self, kind: str) -> None:
        if kind not in ANALYSIS_ITEMS:
            raise ValueError("暂未启用团队周期汇报")

    def publish_department(self, run: CycleRun, department_id: str, texts: dict[str, str]) -> str:
        items = ANALYSIS_ITEMS[run.kind]
        reviewer_id = run.departments[department_id].minister_id
        with self.connection.transaction() as db, db.cursor() as cursor:
            cursor.execute(
                "INSERT INTO analysis_cycle (kind,period_start,period_end,scheduled_date,review_deadline_at) "
                "VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE cycle_id=LAST_INSERT_ID(cycle_id)",
                (run.kind, run.start_date, run.end_date, run.scheduled_date, utc_naive(run.review_deadline_at)),
            )
            cycle_id = cursor.lastrowid
            cursor.execute(
                "SELECT period_start,period_end,scheduled_date FROM analysis_cycle WHERE cycle_id=%s", (cycle_id,),
            )
            cycle = cursor.fetchone()
            if (cycle["period_start"], cycle["period_end"], cycle["scheduled_date"]) != (
                run.start_date, run.end_date, run.scheduled_date,
            ):
                raise ValueError("分析周期与已有记录冲突")
            cursor.execute(
                "INSERT INTO department_analysis (cycle_id,department_id,reviewer_id) VALUES (%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE analysis_id=LAST_INSERT_ID(analysis_id)",
                (cycle_id, department_id, reviewer_id),
            )
            analysis_id = cursor.lastrowid
            for code, _, table in items:
                cursor.execute(
                    f"INSERT INTO {table} (analysis_id,draft_text) VALUES (%s,%s) "
                    f"ON DUPLICATE KEY UPDATE draft_text={table}.draft_text",
                    (analysis_id, texts[code]),
                )
        return f"analysis:{analysis_id}"

    @staticmethod
    def _content_columns(kind: str) -> tuple[str, str]:
        columns = []
        joins = []
        for code, _, table in ANALYSIS_ITEMS[kind]:
            columns.extend((f"{code}.draft_text AS {code}_draft", f"{code}.edited_text AS {code}_edit"))
            joins.append(f"JOIN {table} {code} ON {code}.analysis_id=a.analysis_id")
        return ", ".join(columns), " ".join(joins)

    def _cards(self, kind: str, where: str, params: tuple) -> list[dict]:
        columns, joins = self._content_columns(kind)
        return self.connection.query(
            "SELECT a.analysis_id,a.reviewer_id,a.review_submitted_at,a.department_id,d.name,"
            "c.scheduled_date,c.review_deadline_at, " + columns
            + " FROM department_analysis a JOIN analysis_cycle c USING (cycle_id) "
            "JOIN org_department d ON d.department_id=a.department_id " + joins
            + " WHERE c.kind=%s AND " + where + " ORDER BY c.scheduled_date DESC,a.department_id",
            (kind, *params),
        )

    def pending_drafts(self, kind: str) -> list[ReportDraft]:
        rows = self._cards(
            kind, "NOT EXISTS (SELECT 1 FROM department_analysis newer JOIN analysis_cycle nc USING (cycle_id) "
            "WHERE newer.department_id=a.department_id AND nc.kind=c.kind AND nc.scheduled_date>c.scheduled_date)", (),
        )
        return [
            ReportDraft(task_id=f"analysis:{row['analysis_id']}", date=row["scheduled_date"], name=row["name"],
                owner_id=row["reviewer_id"], sections=tuple(
                    ReportSection(label=label, text=row[code + "_draft"]) for code, label, _ in ANALYSIS_ITEMS[kind]
                ))
            for row in rows
        ]

    def submit(self, kind: str, item_id: str, reviewer_id: str, at: datetime, edits: dict) -> str:
        prefix, _, identifier = item_id.partition(":")
        if prefix != "analysis" or not identifier.isdecimal():
            return "ITEM_NOT_FOUND"
        analysis_id = int(identifier)
        sections = {row["label"]: row.get("text") for row in edits.get("sections", [])}
        items = ANALYSIS_ITEMS[kind]
        if sections.keys() - {label for _, label, _ in items}:
            return "EMPTY_EDITED"
        with self.connection.transaction() as db, db.cursor() as cursor:
            cursor.execute(
                "SELECT a.reviewer_id,c.kind,c.review_deadline_at FROM department_analysis a "
                "JOIN analysis_cycle c USING (cycle_id) WHERE a.analysis_id=%s FOR UPDATE", (analysis_id,),
            )
            card = cursor.fetchone()
            if card is None or card["kind"] != kind or card["reviewer_id"] != reviewer_id:
                return "NOT_YOURS"
            stamp = utc_naive(at)
            if stamp >= card["review_deadline_at"]:
                return "CLOSED"
            for _, label, table in items:
                cursor.execute(f"SELECT draft_text,edited_text FROM {table} WHERE analysis_id=%s", (analysis_id,))
                row = cursor.fetchone()
                if row is None:
                    raise ValueError("该轮分析内容尚未完整生成")
                edited = sections.get(label)
                if edited == row["draft_text"]:
                    edited = None
                if edited != row["edited_text"]:
                    cursor.execute(
                        f"UPDATE {table} SET edited_text=%s WHERE analysis_id=%s", (edited, analysis_id),
                    )
            cursor.execute("UPDATE department_analysis SET review_submitted_at=%s WHERE analysis_id=%s", (stamp, analysis_id))
        return "OK"

    def submitted(self, reviewer_id: str, kind: str) -> dict[str, dict]:
        result = {}
        for row in self._cards(kind, "a.reviewer_id=%s AND a.review_submitted_at IS NOT NULL", (reviewer_id,)):
            sections = [
                {"label": label, "text": row[code + "_edit"]}
                for code, label, _ in ANALYSIS_ITEMS[kind] if row[code + "_edit"] is not None
            ]
            result[f"analysis:{row['analysis_id']}"] = {
                "received_at": row["review_submitted_at"].replace(tzinfo=timezone.utc).astimezone(SHANGHAI).isoformat(),
                "decision": "edit" if sections else "accept", "edited": {"sections": sections},
            }
        return result

    def confirmation(self, run: CycleRun, department_id: str) -> ConfirmationRecord | None:
        records = self._cards(run.kind, "c.scheduled_date=%s AND a.department_id=%s", (run.scheduled_date, department_id))
        if not records or records[0]["review_submitted_at"] is None:
            return None
        row = records[0]
        edits = {code: row[code + "_edit"] for code, _, _ in ANALYSIS_ITEMS[run.kind] if row[code + "_edit"] is not None}
        return ConfirmationRecord(
            record_id=f"analysis:{row['analysis_id']}",
            submitted_at=row["review_submitted_at"].replace(tzinfo=timezone.utc),
            decisions={code: "需修改" if code in edits else "确认无误" for code, _, _ in ANALYSIS_ITEMS[run.kind]},
            edited=edits,
        )

    def read(
        self, start: date, end: date, *, department_ids: set[str] | None, include_team: bool,
    ) -> list[StageRecord]:
        return [
            StageRecord(item_id=f"analysis:{row['analysis_id']}", date=row["scheduled_date"], name=row["name"],
                sections=({"label": "阶段工作进展", "text": row["S04_edit"] or row["S04_draft"]},))
            for row in self._cards("stage", "c.scheduled_date BETWEEN %s AND %s", (start, end))
            if department_ids is None or row["department_id"] in department_ids
        ]