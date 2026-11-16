"""Feishu Bitable implementations of the storage ports in ``data.ports``.

所有飞书特有概念集中在这里：表 ID 与列名映射、人员引用格式
（``[{"id": open_id}]``）、record_id 认行、毫秒时间戳。业务层只见
``data.ports`` 的领域对象，更换存储时整体替换本模块即可。
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

from data.ports import (
    HumanEvaluationWrite,
    ReportConfirmationWrite,
    ReportDraft,
    ReportSection,
)
from schema import TableConfig
from schema.domain import Organization, Person
from tool.bitable_fields import (
    alias_index,
    field_datetime,
    record_fields,
    record_submission_time,
    references,
    resolve_reference,
    scalar,
)
from tool.feishu import BitableService

logger = logging.getLogger(__name__)
SHANGHAI = ZoneInfo("Asia/Shanghai")

# 报告类：草稿表 / 确认表 / 草稿内容字段（按 tables.toml 的字段键）。
# kind 取值与 service.workbuddy_review.models 的 KIND_STAGE / KIND_MONTHLY 一致。
REPORT_TABLES = {
    "stage": ("stage_analysis", "stage_confirmation", ("progress",)),
    "monthly": ("monthly_department_analysis", "monthly_department_confirmation",
                ("personnel_s05", "ideas_s06", "meeting_s07")),
}
# 报告类：确认表里表示「已确认」的列（任一非空即算确认过）。
REPORT_DECISION_KEYS = {
    "stage": ("decision",),
    "monthly": ("personnel_decision", "ideas_decision", "meeting_decision"),
}
# 月报草稿字段 → 确认表的（是否确认列, 修改内容列）。
MONTHLY_CONFIRM = {
    "personnel_s05": ("personnel_decision", "personnel_edited"),
    "ideas_s06": ("ideas_decision", "ideas_edited"),
    "meeting_s07": ("meeting_decision", "meeting_edited"),
}


def _person_ref(person: Person):
    """人员字段：有 open_id 用引用，否则退回姓名（与既有解析的容错一致）。"""
    return [{"id": person.open_id}] if person.open_id else person.name


def _person_ids(person: Person) -> set[str]:
    """一个人在各种引用里可能出现的写法，用于把表里的引用认回人。"""
    return {value for value in (person.person_id, person.name, person.open_id or "",
                                person.source_record_id or "") if value}


def _aliases(organization: Organization):
    """部长引用字段可能写成 person_id / 姓名 / open_id / 源记录号，统一成别名表。"""
    return alias_index(
        (person.person_id,
         (person.person_id, person.name, person.open_id or "",
          person.source_record_id or ""))
        for person in organization.persons
    )


def _day(raw) -> date | None:
    if not raw:
        return None
    try:
        return field_datetime(raw).astimezone(SHANGHAI).date()
    except (ValueError, TypeError):
        return None


def _report_sections(values: dict, fields: dict, content_keys) -> list[ReportSection]:
    sections = []
    for key in content_keys:
        column = fields.get(key)
        if not column:
            continue
        text = str(scalar(values.get(column))).strip()
        if text:
            sections.append(ReportSection(label=column, text=text))
    return sections


class FeishuReportDraftStore:
    """飞书实现：草稿表 + 确认表 → 每部门最近一轮未确认草稿。"""

    def __init__(self, bitable: BitableService, tables: TableConfig,
                 organization_cache) -> None:
        self.bitable = bitable
        self.tables = tables
        self.organization_cache = organization_cache

    def pending_drafts(self, kind: str) -> list[ReportDraft]:
        """每个部长**最近一轮**且还没确认的草稿。

        同一部门可能攒了几轮没确认的草稿，只给最近一轮，别让老师看到旧的。
        """
        spec = REPORT_TABLES.get(kind)
        if spec is None:
            return []
        analysis_name, confirmation_name, content_keys = spec
        table = self.tables.tables.get(analysis_name)
        if table is None or not table.table_id.strip():
            return []
        fields = table.fields
        organization = self.organization_cache.get()
        aliases = _aliases(organization)
        departments = organization.department_map()
        people = organization.person_map()
        confirmed = self._confirmed_task_ids(kind, confirmation_name)
        latest: dict[str, tuple[date, ReportDraft]] = {}
        for row in self.bitable.list_records(table.table_id):
            values = record_fields(row)
            owner = resolve_reference(
                values.get(fields.get("minister_ref", "")), aliases)
            if not owner:
                continue
            task_id = str(scalar(values.get(fields.get("task_id", "")))).strip()
            if not task_id:
                continue
            day = _day(values.get(fields.get("analysis_date", "")))
            sections = _report_sections(values, fields, content_keys)
            if day is None or not sections:
                continue
            minister = people.get(owner)
            department_id = (task_id.rsplit(":", 1)[-1]
                             if ":" in task_id else
                             (minister.department_id if minister else None))
            department = departments.get(department_id or "")
            name = (department.name if department
                    else (minister.name if minister else owner))
            draft = ReportDraft(task_id=task_id, date=day, name=name,
                                owner_id=owner, sections=tuple(sections))
            # 任务编号形如 {run_id}:{department_id}，按部门保留最近一轮。
            key = task_id.rsplit(":", 1)[-1] or owner
            current = latest.get(key)
            if current is None or day > current[0]:
                latest[key] = (day, draft)
        # 只出最近一轮；最近一轮已确认就整轮不出。
        return [draft for _, draft in latest.values()
                if draft.task_id not in confirmed]

    def _confirmed_task_ids(self, kind: str, confirmation_name: str) -> set[str]:
        table = self.tables.tables.get(confirmation_name)
        if table is None or not table.table_id.strip():
            return set()
        fields = table.fields
        keys = REPORT_DECISION_KEYS.get(kind, ())
        confirmed: set[str] = set()
        for row in self.bitable.list_records(table.table_id):
            values = record_fields(row)
            task_id = str(scalar(values.get(fields.get("task_id", "")))).strip()
            if task_id and any(str(scalar(values.get(fields.get(key, "")))).strip()
                               for key in keys):
                confirmed.add(task_id)
        return confirmed


class FeishuHumanEvaluationStore:
    """飞书实现：人工评价表按（被评价人、评价人、审核日）幂等写回。"""

    def __init__(self, bitable: BitableService, tables: TableConfig) -> None:
        self.bitable = bitable
        self.tables = tables

    def upsert(self, write: HumanEvaluationWrite, *, cutoff: datetime) -> bool:
        table = self.tables.tables[write.channel]
        fields = self._row_fields(write)
        for row in self.bitable.list_records(table.table_id):
            if not self._matches(row, table.fields, write):
                continue
            submitted = record_submission_time(
                row, table.fields.get("evaluated_at", ""))
            # 接口截止（默认 21:40）之后的飞书行忽略，不让它压过对话里的批改。
            if (submitted is not None and write.received_at is not None
                    and submitted <= cutoff and submitted >= write.received_at):
                return False
            self.bitable.update_record(table.table_id, str(row["record_id"]), fields)
            return True
        self.bitable.create_record(table.table_id, fields)
        return True

    def _row_fields(self, write: HumanEvaluationWrite) -> dict:
        """只写人工能填的列；评价编号是自动编号、日志原文是查找引用，交给飞书。"""
        fields = self.tables.tables[write.channel].fields
        row = {
            fields["positive_final"]: write.positive,
            fields["improvement_final"]: write.improvement,
            fields["positive_confirmed"]: write.positive_confirmed,
            fields["improvement_confirmed"]: write.improvement_confirmed,
            fields["submitted_by"]: _person_ref(write.evaluator),
            fields["evaluated_at"]: int(write.written_at.timestamp() * 1000),
        }
        if write.channel == "human_evaluations":
            row[fields["backbone_ref"]] = _person_ref(write.person)
        elif fields.get("basic_name"):
            row[fields["basic_name"]] = write.person.name
        return row

    def _matches(self, row: dict, fields: dict,
                 write: HumanEvaluationWrite) -> bool:
        """按「被审核人 + 评价时间当天」认行。"""
        values = record_fields(row)
        if write.channel == "human_evaluations":
            if not set(references(values.get(fields.get("backbone_ref", "")))).intersection(
                    _person_ids(write.person)):
                return False
        elif (scalar(values.get(fields.get("basic_name", ""))).strip()
                != write.person.name.strip()):
            return False
        authors = set(references(values.get(fields.get("submitted_by", ""))))
        if authors and not authors.intersection(_person_ids(write.evaluator)):
            return False
        when = values.get(fields.get("evaluated_at", ""))
        if when:
            try:
                if field_datetime(when).astimezone(SHANGHAI).date() != write.review_day:
                    return False
            except (TypeError, ValueError):
                return False
        return True


class FeishuReportConfirmationStore:
    """飞书实现：报告确认表按任务编号幂等写回。"""

    def __init__(self, bitable: BitableService, tables: TableConfig) -> None:
        self.bitable = bitable
        self.tables = tables

    def supports(self, kind: str) -> bool:
        spec = REPORT_TABLES.get(kind)
        if spec is None:
            return False
        table = self.tables.tables.get(spec[1])
        return table is not None and bool(table.table_id.strip())

    def upsert(self, write: ReportConfirmationWrite, *, cutoff: datetime) -> bool:
        """按业务键找现有行：截止前飞书那边更晚就保留，否则覆盖；没有就新建。"""
        spec = REPORT_TABLES.get(write.kind)
        if spec is None:
            return False
        analysis_name, confirmation_name, _ = spec
        table = self.tables.tables.get(confirmation_name)
        if table is None or not table.table_id.strip():
            return False
        analysis = self.tables.tables.get(analysis_name)
        key_to_label = dict(analysis.fields.items()) if analysis else {}
        fields = self._row_fields(write, table.fields, key_to_label)
        column = table.fields["task_id"]
        for row in self.bitable.list_records(table.table_id):
            if scalar(record_fields(row).get(column)) != write.task_id:
                continue
            submitted = record_submission_time(
                row, table.fields.get("evaluated_at", ""))
            if (submitted is not None and write.received_at is not None
                    and submitted <= cutoff and submitted >= write.received_at):
                return False
            self.bitable.update_record(table.table_id, str(row["record_id"]), fields)
            return True
        self.bitable.create_record(table.table_id, fields)
        return True

    @staticmethod
    def _row_fields(write: ReportConfirmationWrite, fields: dict,
                    key_to_label: dict) -> dict:
        sections = dict(write.edited)
        row = {fields["task_id"]: write.task_id}
        if write.kind == "stage":
            text = "\n".join(value for value in sections.values() if value)
            row[fields["decision"]] = "确认无误" if write.accept or not text else "需修改"
            if text:
                row[fields["edited"]] = text
            return row
        for key, (decision_key, edited_key) in MONTHLY_CONFIRM.items():
            text = sections.get(key_to_label.get(key, "")) if not write.accept else ""
            if text:
                row[fields[decision_key]] = "需修改"
                row[fields[edited_key]] = text
            else:
                row[fields[decision_key]] = "确认无误"
        return row
