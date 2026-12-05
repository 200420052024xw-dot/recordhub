from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from recordhub.internal.kernel import SHANGHAI, StrictModel
from recordhub.internal.organization import Department, Person
from recordhub.internal.worklog.models import DailySnapshot, UnitStatus
from recordhub.internal.worklog.units import (
    effective_text,
    units_closed_for,
    units_for_log,
)


class DocumentBlock(StrictModel):
    kind: Literal["text", "divider"]
    text: str = ""
    heading: int | None = None
    link_key: str | None = None


class DocumentSpec(StrictModel):
    key: str
    title: str
    folder_segments: list[str]
    blocks: list[DocumentBlock]


def text(text: str, *, heading: int | None = None, link_key: str | None = None) -> DocumentBlock:
    return DocumentBlock(kind="text", text=text, heading=heading, link_key=link_key)


def divider() -> DocumentBlock:
    return DocumentBlock(kind="divider")


def team_doc_title(target_date: date) -> str:
    return f"{target_date:%m-%d} 团队日志"


def department_doc_title(target_date: date, department: Department) -> str:
    return f"{target_date:%m-%d} {department.name}日志"


def group_doc_title(target_date: date, department_name: str, backbone: Person) -> str:
    return f"{target_date:%m-%d} {department_name}·{backbone.name}同学小组日志"


def _backbone_flag(role: str) -> str:
    if role == "骨干学生":
        return "是"
    if role == "基层学生":
        return "否"
    return "不适用"


def _date_line(target_date: date) -> str:
    return f"{target_date.year}年{target_date.month}月{target_date.day}日"


def _datetime_line(value: datetime) -> str:
    local = value.astimezone(SHANGHAI)
    return f"{local.year}年{local.month}月{local.day}日 {local:%H:%M}"


def _stats_blocks(
    snapshot: DailySnapshot,
    person_ids: list[str],
    prefix: str,
    *,
    named: bool,
) -> list[DocumentBlock]:
    submitted_ids = {
        person_id
        for person_id, status in snapshot.submission_status.items()
        if status.submitted
    }
    missing = [person_id for person_id in person_ids if person_id not in submitted_ids]
    people = snapshot.organization.person_map()
    blocks = [
        text(prefix),
        text(f"-应交人数：{len(person_ids)}"),
        text(f"-已交人数：{len(person_ids) - len(missing)}"),
    ]
    if named and missing:
        names = "、".join(sorted(people[person_id].name for person_id in missing))
        blocks.append(text(f"-未交人数：{len(missing)}（{names}未交）"))
    else:
        blocks.append(text(f"-未交人数：{len(missing)}"))
    return blocks


def _evaluation_blocks(snapshot: DailySnapshot, unit) -> list[DocumentBlock]:
    if unit is None:
        return [text("未评价")]
    people = snapshot.organization.person_map()
    source, positive, improvement = effective_text(snapshot, unit)
    evaluator = people.get(unit.evaluator_id)
    if source == "FAILED" or unit.status == UnitStatus.FAILED:
        return [text("-评价：评价生成失败（可重评）")]
    if source == "HUMAN" and evaluator is not None:
        role = evaluator.role
        membership = (
            snapshot.organization.membership(unit.evaluator_id, unit.department_ids[0])
            if unit.department_ids
            else None
        )
        if membership is not None:
            role = membership.role
        label = f"-评价人：{evaluator.name}，{role}"
    elif unit.manual_skipped:
        label = "-评价人：系统AI（人工未评价）"
    else:
        label = "-评价人：系统AI"
    blocks = [text(label)]
    evaluated_at = unit.confirmed_at or unit.evaluated_at
    if evaluated_at is not None:
        blocks.append(text(f"-评价时间：{_datetime_line(evaluated_at)}"))
    blocks.append(text(f"-肯定之处：{positive or '无'}"))
    if unit.fallback == "unparsed" and source != "HUMAN":
        return blocks
    blocks.append(text(f"-改进之处：{improvement or '无'}"))
    return blocks


def _person_blocks(
    snapshot: DailySnapshot,
    person: Person,
    department: Department | None,
    department_id: str | None = None,
) -> list[DocumentBlock]:
    organization = snapshot.organization
    membership = (
        organization.membership(person.person_id, department_id)
        if department_id
        else None
    )
    if membership is None:
        membership = next(iter(person.membership_list()), None)
    role = membership.role if membership is not None else person.role
    department_line = (
        f"-所属部门：{department.department_id}·{department.name}"
        if department
        else "-所属部门：无"
    )
    blocks = [
        text(f"{person.name}的日志", heading=3),
        text(department_line),
        text(f"-角色：{role}"),
        text(f"-是否为骨干：{_backbone_flag(role)}"),
        text(f"-时间：{_date_line(snapshot.target_date)}"),
    ]
    logs = sorted(
        (log for log in snapshot.logs if log.person_id == person.person_id),
        key=lambda log: (log.submitted_at, log.log_id),
    )
    if not logs:
        return [
            *blocks,
            text("日志内容", heading=4),
            text("未填写日志"),
            text("评价", heading=4),
            text("未评价"),
        ]
    for log in logs:
        blocks.append(text("日志内容", heading=4))
        for chunk in log.content().split("\n\n"):
            if chunk.strip():
                blocks.append(text(chunk))
        blocks.append(text("评价", heading=4))
        units = units_for_log(snapshot, log.log_id)
        if department_id is not None:
            units = [unit for unit in units if department_id in unit.department_ids]
        if not units:
            blocks.append(text("未评价"))
            continue
        for unit in units:
            blocks.extend(_evaluation_blocks(snapshot, unit))
    return blocks


class DailyReportBuilder:
    def build(self, snapshot: DailySnapshot) -> list[DocumentSpec]:
        people = snapshot.organization.person_map()
        target_date = snapshot.target_date
        active = sorted(
            (
                department
                for department in snapshot.organization.departments
                if department.active and department.minister_id
            ),
            key=lambda item: item.department_id,
        )
        specs: list[DocumentSpec] = []
        group_keys: dict[str, list[str]] = {}

        for department in active:
            minister = people[department.minister_id]
            members = snapshot.organization.members_in_department(department.department_id)
            backbones = sorted(
                (
                    person
                    for person, membership in members
                    if membership.role == "骨干学生"
                ),
                key=lambda item: item.person_id,
            )
            department_group_keys: list[str] = []
            group_members: dict[str, list[str]] = {}
            for backbone in backbones:
                direct = sorted(
                    (
                        person
                        for person, membership in members
                        if membership.role == "基层学生"
                        and membership.leader_id == backbone.person_id
                    ),
                    key=lambda item: item.person_id,
                )
                if not units_closed_for(
                    snapshot,
                    backbone.person_id,
                    department.department_id,
                ):
                    continue
                member_ids = [backbone.person_id, *[person.person_id for person in direct]]
                group_members[backbone.person_id] = member_ids
                title = group_doc_title(target_date, department.name, backbone)
                blocks = [text(title, heading=1)]
                for index, person_id in enumerate(member_ids):
                    if index:
                        blocks.append(divider())
                    blocks.extend(
                        _person_blocks(
                            snapshot,
                            people[person_id],
                            department,
                            department.department_id,
                        )
                    )
                key = (
                    f"{target_date}:MEMBERS:"
                    f"{department.department_id}:{backbone.person_id}"
                )
                specs.append(
                    DocumentSpec(
                        key=key,
                        title=title,
                        folder_segments=[
                            target_date.isoformat(),
                            f"{minister.name}_{department.department_id}",
                            f"{backbone.name}_{backbone.person_id}",
                        ],
                        blocks=blocks,
                    )
                )
                department_group_keys.append(key)
            group_keys[department.department_id] = department_group_keys

            required = [
                unit
                for unit in snapshot.evaluation_units.values()
                if department.department_id in unit.department_ids
            ]
            if any(unit.status != UnitStatus.CONFIRMED for unit in required):
                continue
            if any(
                key not in {spec.key for spec in specs}
                for key in department_group_keys
            ):
                continue
            title = department_doc_title(target_date, department)
            blocks = [text(title, heading=1)]
            for index, backbone in enumerate(backbones):
                if index:
                    blocks.append(divider())
                blocks.append(text(f"{backbone.name}同学", heading=3))
                blocks.extend(
                    _stats_blocks(
                        snapshot,
                        group_members.get(backbone.person_id, [backbone.person_id]),
                        "该小组提交情况",
                        named=True,
                    )
                )
                child_key = (
                    f"{target_date}:MEMBERS:"
                    f"{department.department_id}:{backbone.person_id}"
                )
                blocks.append(
                    text(
                        f"【{group_doc_title(target_date, department.name, backbone)}】",
                        link_key=child_key,
                    )
                )
            specs.append(
                DocumentSpec(
                    key=f"{target_date}:DEPARTMENT:{department.department_id}",
                    title=title,
                    folder_segments=[
                        target_date.isoformat(),
                        f"{minister.name}_{department.department_id}",
                    ],
                    blocks=blocks,
                )
            )

        department_keys = {
            f"{target_date}:DEPARTMENT:{department.department_id}"
            for department in active
        }
        if department_keys <= {spec.key for spec in specs}:
            blocks = [text(team_doc_title(target_date), heading=1)]
            blocks.extend(
                _stats_blocks(
                    snapshot,
                    list(snapshot.submission_status),
                    "提交情况",
                    named=False,
                )
            )
            for department in active:
                minister = people[department.minister_id]
                blocks.append(divider())
                blocks.append(text(f"{minister.name}老师部门：", heading=3))
                department_ids = [
                    person.person_id
                    for person, _membership in snapshot.organization.members_in_department(
                        department.department_id
                    )
                    if person.person_id in snapshot.submission_status
                ]
                blocks.extend(
                    _stats_blocks(
                        snapshot,
                        department_ids,
                        "部门提交情况",
                        named=False,
                    )
                )
                blocks.append(
                    text(
                        f"【{department_doc_title(target_date, department)}】",
                        link_key=f"{target_date}:DEPARTMENT:{department.department_id}",
                    )
                )
            specs.append(
                DocumentSpec(
                    key=f"{target_date}:TEAM",
                    title=team_doc_title(target_date),
                    folder_segments=[target_date.isoformat()],
                    blocks=blocks,
                )
            )
        return specs
