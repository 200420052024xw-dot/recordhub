"""飞书存储适配器（data.feishu_adapters）的单元测试。

全部使用假 BitableService，不访问飞书。覆盖从 ReviewService 迁移过来的
三类读写：人工评价 upsert、报告草稿读取、报告确认 upsert。
"""

from __future__ import annotations

import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from data.feishu_adapters import (
    FeishuHumanEvaluationStore,
    FeishuReportConfirmationStore,
    FeishuReportDraftStore,
)
from data.ports import HumanEvaluationWrite, ReportConfirmationWrite
from schema import TableConfig, TableDefinition
from schema.domain import Department, Organization, Person

SHANGHAI = ZoneInfo("Asia/Shanghai")


def millis(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=SHANGHAI)


class FakeBitable:
    """只实现适配器用到的三个方法，记录写操作供断言。"""

    def __init__(self, tables: dict[str, list[dict]] | None = None) -> None:
        self.tables = {name: list(rows) for name, rows in (tables or {}).items()}
        self.created: list[tuple[str, dict]] = []
        self.updated: list[tuple[str, str, dict]] = []

    def list_records(self, table_id: str, field_names=None) -> list[dict]:
        return [dict(row) for row in self.tables.get(table_id, [])]

    def create_record(self, table_id: str, fields: dict) -> dict:
        self.created.append((table_id, dict(fields)))
        record = {"record_id": f"rec-new-{len(self.created)}", "fields": dict(fields)}
        self.tables.setdefault(table_id, []).append(record)
        return record

    def update_record(self, table_id: str, record_id: str, fields: dict) -> dict:
        self.updated.append((table_id, record_id, dict(fields)))
        for row in self.tables.get(table_id, []):
            if row.get("record_id") == record_id:
                row["fields"].update(fields)
                return dict(row)
        raise LookupError(record_id)


def make_person(person_id: str, name: str, role: str = "骨干学生",
                open_id: str | None = None) -> Person:
    return Person(person_id=person_id, name=name, role=role,
                  department_id="dept-1", open_id=open_id)


class StaticOrganizationCache:
    def __init__(self, organization: Organization) -> None:
        self.organization = organization

    def get(self) -> Organization:
        return self.organization


REVIEW_DAY = date(2026, 11, 11)

HUMAN_TABLES = TableConfig(tables={
    "human_evaluations": TableDefinition(
        table_id="tbl-minister",
        fields={"positive_final": "肯定之处", "improvement_final": "改进之处",
                "positive_confirmed": "肯定确认", "improvement_confirmed": "改进确认",
                "submitted_by": "填写人", "evaluated_at": "评价时间",
                "backbone_ref": "被审核骨干"}),
    "human_evaluations_backbone": TableDefinition(
        table_id="tbl-backbone",
        fields={"positive_final": "肯定之处", "improvement_final": "改进之处",
                "positive_confirmed": "肯定确认", "improvement_confirmed": "改进确认",
                "submitted_by": "填写人", "evaluated_at": "评价时间",
                "basic_name": "基层姓名"}),
})


def human_write(channel: str, person: Person, evaluator: Person,
                *, accept: bool = False, edited_positive: str = "",
                received_at: datetime | None = None,
                written_at: datetime | None = None) -> HumanEvaluationWrite:
    return HumanEvaluationWrite(
        channel=channel, person=person, evaluator=evaluator,
        review_day=REVIEW_DAY,
        positive="编辑后的肯定" if edited_positive else "AI 肯定",
        improvement="AI 改进",
        positive_confirmed=("确认无误" if accept or not edited_positive else "需修改"),
        improvement_confirmed="确认无误",
        received_at=received_at or at(REVIEW_DAY, 20, 0),
        written_at=written_at or at(REVIEW_DAY, 21, 41),
    )


class FeishuHumanEvaluationStoreTests(unittest.TestCase):
    def setUp(self):
        self.bitable = FakeBitable()
        self.store = FeishuHumanEvaluationStore(self.bitable, HUMAN_TABLES)
        self.subject = make_person("p1", "张三", open_id="ou-zhang")
        self.evaluator = make_person("m1", "李部长", role="部长", open_id="ou-li")

    def test_creates_minister_channel_row_with_person_refs(self):
        write = human_write("human_evaluations", self.subject, self.evaluator,
                            edited_positive="编辑后的肯定")
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        self.assertEqual(len(self.bitable.created), 1)
        table_id, fields = self.bitable.created[0]
        self.assertEqual(table_id, "tbl-minister")
        self.assertEqual(fields["被审核骨干"], [{"id": "ou-zhang"}])
        self.assertEqual(fields["填写人"], [{"id": "ou-li"}])
        self.assertEqual(fields["肯定之处"], "编辑后的肯定")
        self.assertEqual(fields["肯定确认"], "需修改")
        self.assertEqual(fields["改进确认"], "确认无误")
        self.assertEqual(fields["评价时间"], millis(at(REVIEW_DAY, 21, 41)))

    def test_updates_matching_row_when_feishu_row_is_older(self):
        self.bitable.tables["tbl-minister"] = [{
            "record_id": "rec-1",
            "fields": {"被审核骨干": [{"id": "ou-zhang"}],
                       "填写人": [{"id": "ou-li"}],
                       "评价时间": millis(at(REVIEW_DAY, 8, 0))},
        }]
        write = human_write("human_evaluations", self.subject, self.evaluator,
                            accept=True, received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        self.assertEqual(self.bitable.created, [])
        self.assertEqual(self.bitable.updated,
                         [("tbl-minister", "rec-1", self.bitable.updated[0][2])])
        self.assertEqual(self.bitable.tables["tbl-minister"][0]["fields"]["肯定之处"],
                         "AI 肯定")

    def test_keeps_feishu_row_when_it_is_newer_than_review(self):
        self.bitable.tables["tbl-minister"] = [{
            "record_id": "rec-1",
            "fields": {"被审核骨干": [{"id": "ou-zhang"}],
                       "填写人": [{"id": "ou-li"}],
                       "评价时间": millis(at(REVIEW_DAY, 20, 30))},
        }]
        write = human_write("human_evaluations", self.subject, self.evaluator,
                            received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertFalse(written)
        self.assertEqual(self.bitable.created, [])
        self.assertEqual(self.bitable.updated, [])

    def test_backbone_channel_uses_basic_name(self):
        basic = make_person("b1", "小明", role="基层学生")
        backbone = make_person("g1", "王骨干", open_id="ou-wang")
        write = human_write("human_evaluations_backbone", basic, backbone)
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        _, fields = self.bitable.created[0]
        self.assertEqual(fields["基层姓名"], "小明")
        self.assertNotIn("被审核骨干", fields)
        self.assertEqual(fields["填写人"], [{"id": "ou-wang"}])

    def test_row_of_another_day_is_not_matched(self):
        self.bitable.tables["tbl-minister"] = [{
            "record_id": "rec-old",
            "fields": {"被审核骨干": [{"id": "ou-zhang"}],
                       "填写人": [{"id": "ou-li"}],
                       "评价时间": millis(at(date(2026, 11, 10), 9, 0))},
        }]
        write = human_write("human_evaluations", self.subject, self.evaluator)
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        # 旧行不动，新建一行。
        self.assertEqual(self.bitable.updated, [])
        self.assertEqual(len(self.bitable.created), 1)


class FeishuReportDraftStoreTests(unittest.TestCase):
    def setUp(self):
        self.tables = TableConfig(tables={
            "stage_analysis": TableDefinition(
                table_id="tbl-stage-draft",
                fields={"minister_ref": "部长", "task_id": "任务编号",
                        "analysis_date": "日期", "progress": "进展"}),
            "stage_confirmation": TableDefinition(
                table_id="tbl-stage-confirm",
                fields={"task_id": "任务编号", "decision": "确认",
                        "edited": "修改内容"}),
        })
        self.minister = make_person("m1", "张部长", role="部长", open_id="ou-m1")
        organization = Organization(
            persons=[self.minister],
            departments=[Department(department_id="dept-1", name="技术部")],
        )
        self.cache = StaticOrganizationCache(organization)

    def draft_row(self, record_id: str, task_id: str, day: date, text: str) -> dict:
        return {"record_id": record_id,
                "fields": {"任务编号": task_id, "部长": "m1",
                           "日期": millis(at(day, 4, 0)), "进展": text}}

    def store(self, drafts: list[dict], confirmations: list[dict] | None = None
              ) -> FeishuReportDraftStore:
        bitable = FakeBitable({
            "tbl-stage-draft": drafts,
            "tbl-stage-confirm": confirmations or [],
        })
        return FeishuReportDraftStore(bitable, self.tables, self.cache)

    def test_only_latest_round_per_department_is_returned(self):
        drafts = [
            self.draft_row("r1", "runA:dept-1", date(2026, 11, 1), "第一轮"),
            self.draft_row("r2", "runB:dept-1", date(2026, 11, 4), "第二轮"),
        ]
        result = self.store(drafts).pending_drafts("stage")
        self.assertEqual([draft.task_id for draft in result], ["runB:dept-1"])
        draft = result[0]
        self.assertEqual(draft.owner_id, "m1")
        self.assertEqual(draft.name, "技术部")
        self.assertEqual(draft.date, date(2026, 11, 4))
        self.assertEqual([(section.label, section.text) for section in draft.sections],
                         [("进展", "第二轮")])

    def test_confirmed_latest_round_is_hidden(self):
        drafts = [self.draft_row("r2", "runB:dept-1", date(2026, 11, 4), "第二轮")]
        confirmations = [{"record_id": "c1",
                          "fields": {"任务编号": "runB:dept-1", "确认": "确认无误"}}]
        result = self.store(drafts, confirmations).pending_drafts("stage")
        self.assertEqual(result, [])

    def test_missing_table_config_returns_empty(self):
        empty_tables = TableConfig(tables={})
        bitable = FakeBitable()
        cache = StaticOrganizationCache(
            Organization(persons=[], departments=[]))
        store = FeishuReportDraftStore(bitable, empty_tables, cache)
        self.assertEqual(store.pending_drafts("stage"), [])
        self.assertEqual(store.pending_drafts("monthly"), [])


class FeishuReportConfirmationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tables = TableConfig(tables={
            "stage_analysis": TableDefinition(
                table_id="tbl-stage-draft",
                fields={"progress": "进展"}),
            "stage_confirmation": TableDefinition(
                table_id="tbl-stage-confirm",
                fields={"task_id": "任务编号", "decision": "确认",
                        "edited": "修改内容"}),
            "monthly_department_analysis": TableDefinition(
                table_id="tbl-monthly-draft",
                fields={"personnel_s05": "人员建议", "ideas_s06": "创意清单",
                        "meeting_s07": "例会重点"}),
            "monthly_department_confirmation": TableDefinition(
                table_id="tbl-monthly-confirm",
                fields={"task_id": "任务编号",
                        "personnel_decision": "人员确认", "personnel_edited": "人员修改",
                        "ideas_decision": "创意确认", "ideas_edited": "创意修改",
                        "meeting_decision": "例会确认", "meeting_edited": "例会修改"}),
        })
        self.bitable = FakeBitable()
        self.store = FeishuReportConfirmationStore(self.bitable, self.tables)

    def test_supports_reflects_table_config(self):
        self.assertTrue(self.store.supports("stage"))
        self.assertTrue(self.store.supports("monthly"))
        self.assertFalse(self.store.supports("log"))

    def test_stage_write_joins_edited_sections(self):
        write = ReportConfirmationWrite(
            kind="stage", task_id="runB:dept-1", accept=False,
            edited={"进展": "改后的进展"}, received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        _, fields = self.bitable.created[0]
        self.assertEqual(fields["任务编号"], "runB:dept-1")
        self.assertEqual(fields["确认"], "需修改")
        self.assertEqual(fields["修改内容"], "改后的进展")

    def test_stage_accept_writes_confirmed_without_edited(self):
        write = ReportConfirmationWrite(
            kind="stage", task_id="runB:dept-1", accept=True,
            edited={}, received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        _, fields = self.bitable.created[0]
        self.assertEqual(fields["确认"], "确认无误")
        self.assertNotIn("修改内容", fields)

    def test_monthly_write_marks_each_section(self):
        write = ReportConfirmationWrite(
            kind="monthly", task_id="runM:dept-1", accept=False,
            edited={"人员建议": "改后的人员建议"},
            received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        _, fields = self.bitable.created[0]
        self.assertEqual(fields["人员确认"], "需修改")
        self.assertEqual(fields["人员修改"], "改后的人员建议")
        self.assertEqual(fields["创意确认"], "确认无误")
        self.assertEqual(fields["例会确认"], "确认无误")

    def test_monthly_accept_confirms_every_section(self):
        write = ReportConfirmationWrite(
            kind="monthly", task_id="runM:dept-1", accept=True,
            edited={"人员建议": "改后的人员建议"},
            received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        _, fields = self.bitable.created[0]
        self.assertEqual(fields["人员确认"], "确认无误")
        self.assertNotIn("人员修改", fields)

    def test_existing_task_row_is_updated(self):
        self.bitable.tables["tbl-stage-confirm"] = [{
            "record_id": "rec-1",
            "fields": {"任务编号": "runB:dept-1",
                       "评价时间": millis(at(REVIEW_DAY, 8, 0))},
        }]
        write = ReportConfirmationWrite(
            kind="stage", task_id="runB:dept-1", accept=True,
            edited={}, received_at=at(REVIEW_DAY, 20, 0))
        written = self.store.upsert(write, cutoff=at(REVIEW_DAY, 21, 40))
        self.assertTrue(written)
        self.assertEqual(self.bitable.created, [])
        self.assertEqual(len(self.bitable.updated), 1)
        self.assertEqual(
            self.bitable.tables["tbl-stage-confirm"][0]["fields"]["确认"], "确认无误")


if __name__ == "__main__":
    unittest.main()
