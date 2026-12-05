"""Organization rules shared by every directory implementation.

The MySQL directory validates with these functions,
so one place decides what a healthy organization looks like.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence

from recordhub.internal.organization.models import Department, Person

ROLE_BASIC = "基层学生"
ROLE_BACKBONE = "骨干学生"
ROLE_MINISTER = "部长"
ROLE_LEADER = "团队负责人"
ROLE_ADMIN = "管理员"

# Roles that describe a tenure inside one department.
MEMBERSHIP_ROLES = frozenset({ROLE_BASIC, ROLE_BACKBONE, ROLE_MINISTER})
# Roles that describe an appointment across the whole organization.
OFFICES = frozenset({ROLE_LEADER, ROLE_ADMIN})
# Roles that receive notifications and therefore need a WeCom userid.
NOTIFIABLE_ROLES = frozenset({ROLE_BACKBONE, ROLE_MINISTER})


def is_backbone(person: Person) -> bool:
    """A person counts as a backbone when any tenure is a backbone role."""
    return person.role == ROLE_BACKBONE or any(
        item.role == ROLE_BACKBONE for item in person.membership_list()
    )


def needs_wecom_userid(person: Person) -> bool:
    """会收到通知的人都需要企业微信成员账号。"""
    if person.org_office in OFFICES:
        return True
    if person.role in NOTIFIABLE_ROLES:
        return True
    return any(item.role in NOTIFIABLE_ROLES for item in person.membership_list())


def backbone_missing_wecom_userid(persons: Iterable[Person]) -> list[Person]:
    """仅用于提醒：新入组的骨干可能还没绑定企业微信账号。"""
    return [
        person
        for person in persons
        if person.active and not person.wecom_userid and is_backbone(person)
    ]


def team_leader_id(persons: Sequence[Person]) -> str | None:
    leaders = [person.person_id for person in persons if person.org_office == ROLE_LEADER]
    return leaders[0] if len(leaders) == 1 else None


def find_anomalies(
    departments: Sequence[Department],
    persons: Sequence[Person],
) -> list[str]:
    anomalies: list[str] = []
    person_by_id = {person.person_id: person for person in persons if person.person_id}
    person_ids = set(person_by_id)
    department_ids = {item.department_id for item in departments if item.department_id}
    membership_by_key: dict[tuple[str, str], object] = {}
    subject_roles: dict[tuple[str, str], set[str]] = defaultdict(set)
    evaluator_roles: dict[str, set[str]] = defaultdict(set)
    for person in persons:
        anomalies.extend(
            person_anomalies(person, person_by_id, person_ids, department_ids)
        )
        for item in person.membership_list():
            key = (person.person_id, item.department_id)
            if key in membership_by_key:
                anomalies.append(
                    f"人员「{person.name}」在部门 {item.department_id} 存在重复成员关系"
                )
            membership_by_key[key] = item
            if item.role in {ROLE_BASIC, ROLE_BACKBONE} and item.leader_id:
                subject_roles[(person.person_id, item.leader_id)].add(item.role)
            if item.role in {ROLE_BACKBONE, ROLE_MINISTER}:
                evaluator_roles[person.person_id].add(item.role)
    for (person_id, evaluator_id), roles in subject_roles.items():
        if len(roles) > 1:
            person = person_by_id.get(person_id)
            evaluator = person_by_id.get(evaluator_id)
            anomalies.append(
                f"人员「{person.name if person else person_id}」与评价人"
                f"「{evaluator.name if evaluator else evaluator_id}」在多个部门"
                "的被评价角色不同，无法共用同一条评价"
            )
    for person_id, roles in evaluator_roles.items():
        if len(roles) > 1:
            anomalies.append(
                f"人员「{person_by_id[person_id].name}」在不同部门承担不同评价角色"
                f"（{'/'.join(sorted(roles))}），无法共用同一条评价"
            )
    for department in departments:
        if department.active and department.minister_id not in person_ids:
            anomalies.append(f"部门 {department.department_id} 缺少有效部长")
    if sum(person.org_office == ROLE_LEADER for person in persons) != 1:
        anomalies.append("必须且只能配置一名团队负责人")
    return anomalies


def person_anomalies(
    person: Person,
    person_by_id: dict[str, Person],
    person_ids: set[str],
    department_ids: set[str],
) -> list[str]:
    anomalies: list[str] = []
    label = f"人员「{person.name or '未知'}」（ID：{person.person_id or '未填'}）"
    if not person.person_id or not person.name or not person.role:
        anomalies.append(f"人员记录缺少编号、姓名或角色: {person.name or '未知'}")
    if person.org_office is not None and person.org_office not in OFFICES:
        anomalies.append(f"{label} 的组织职务无效：{person.org_office}")
    memberships = person.membership_list()
    if not person.org_office and not memberships:
        anomalies.append(f"{label} 没有成员关系")
    if memberships and sum(item.primary for item in memberships) != 1:
        anomalies.append(f"{label} 必须恰好有一条主部门关系")
    seen_departments: set[str] = set()
    for item in memberships:
        if item.department_id in seen_departments:
            anomalies.append(f"{label} 在部门 {item.department_id} 存在重复成员关系")
        seen_departments.add(item.department_id)
        if item.department_id not in department_ids:
            anomalies.append(f"{label} 的部门 {item.department_id} 不存在")
        if item.role not in MEMBERSHIP_ROLES:
            anomalies.append(f"{label} 在部门 {item.department_id} 的角色无效：{item.role}")
        if item.role in {ROLE_BASIC, ROLE_BACKBONE}:
            if not item.leader_id:
                anomalies.append(f"{label} 在部门 {item.department_id} 没有直属上级")
            elif item.leader_id not in person_ids:
                anomalies.append(f"{label} 在部门 {item.department_id} 的直属上级不存在")
            elif item.leader_id == person.person_id:
                anomalies.append(f"{label} 的直属上级不能是本人")
            else:
                expected = ROLE_BACKBONE if item.role == ROLE_BASIC else ROLE_MINISTER
                leader = person_by_id[item.leader_id]
                leader_membership = next(
                    (
                        one
                        for one in leader.membership_list()
                        if one.department_id == item.department_id
                    ),
                    None,
                )
                if leader_membership is None:
                    anomalies.append(
                        f"{label} 的直属上级「{leader.name}」不在部门 {item.department_id}"
                    )
                elif leader_membership.role != expected:
                    anomalies.append(
                        f"{label} 在部门 {item.department_id} 的直属上级角色应为 {expected}"
                    )
    if person.department_id and person.department_id not in department_ids:
        anomalies.append(f"{label} 的主部门不存在")
    primary = next((item for item in memberships if item.primary), None)
    if primary and person.department_id and primary.department_id != person.department_id:
        anomalies.append(f"{label} 的主部门与人员表所属部门不一致")
    if person.leader_id and person.leader_id not in person_ids:
        anomalies.append(f"{label} 的直属上级不存在")
    return anomalies
