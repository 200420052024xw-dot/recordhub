"""提交提醒与督办通知：未交成员提醒、部长晨报/审批提醒、学生反馈、评价督办。

所有通知走企微应用消息（微信插件同步到个人微信）。消息纯文本 + 链接，
链接指向网页端（姓名+手机后四位登录，不依赖 OAuth）。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Literal, Protocol

from recordhub.internal.notification import (
    DeliveryContext,
    DeliveryMode,
    DeliveryResult,
    NotificationRequest,
)
from recordhub.internal.organization import Person
from recordhub.internal.worklog.models import DailySnapshot, UnitStatus, WorkLog
from recordhub.internal.worklog.rules import date_cn, greeting
from recordhub.internal.worklog.submission import submittable_departments
from recordhub.internal.worklog.units import evaluation_table_for

MINISTER_TABLE = "human_evaluations"
# 企微文本消息上限 2048 字节（UTF-8）；日志原文在消息里限长，整体超限时撤掉原文保评价。
_EXCERPT_LIMIT = 260
_MAX_WECOM_BYTES = 1900


def _excerpt(text: str, limit: int = _EXCERPT_LIMIT) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip() + "……（原文过长，已截断）"


def _log_original(log: WorkLog) -> str:
    """反馈消息里的原文浓缩：取第一个非空字段的一句话，最多 60 字。"""
    for value in (log.progress, log.difficulties, log.reflection, log.other):
        text = (value or "").strip()
        if text:
            return _excerpt(text, 60)
    return "（未填写内容）"


class Clock(Protocol):
    def now(self) -> datetime: ...


class ReminderOrganization(Protocol):
    """OrganizationDirectory.get() 返回的 Organization 的子集。"""

    persons: list
    departments: list

    def person_map(self) -> dict: ...

    def department_map(self) -> dict: ...

    def members_in_department(self, department_id: str, roles=None) -> list: ...


class ReminderInbox(Protocol):
    def pending(self, target_date: date) -> dict: ...

    def logs_for_date(self, target_date: date, organization) -> tuple[list, dict]: ...


class ReminderStats(Protocol):
    def publish(self, target_date, organization, logs, *, kind: str = "final") -> dict: ...

    def final(self, target_date) -> dict[str, dict]: ...


class ReminderSnapshots(Protocol):
    def load_snapshot(self, target_date) -> DailySnapshot | None: ...


class ReminderSender(Protocol):
    def send(self, request: NotificationRequest, context: DeliveryContext) -> DeliveryResult: ...


class WorklogReminderService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization,
        inbox: ReminderInbox,
        notifications: ReminderSender,
        stats: ReminderStats,
        snapshots: ReminderSnapshots,
        web_base_url: str = "",
        supervisor_userid: str = "",
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.inbox = inbox
        self.notifications = notifications
        self.stats = stats
        self.snapshots = snapshots
        self.web_base_url = web_base_url.rstrip("/")
        self.supervisor_userid = supervisor_userid.strip()

    # ------------------------------------------------------------- 成员提醒

    def remind_unsubmitted(self, target_date: date, *, kind: str) -> dict[str, object]:
        """22:00/23:00 两轮：给当天还没交日志的人发提醒，并拍提交统计快照。

        缺交按「人 × 部门」判定：应交部门 = 有基层/骨干任职且部门在编；
        只要还有一个应交部门没交，就提醒本人一次并点名缺交部门。
        """
        organization = self.organization.get()
        covered: dict[str, set[str]] = defaultdict(set)
        for item in self.inbox.pending(target_date).values():
            if item.person_id and item.department_id:
                covered[item.person_id].add(item.department_id)
        departments = organization.department_map()
        missing: list[tuple[Person, list[str]]] = []
        for person in organization.persons:
            if not person.active:
                continue
            expected = set(submittable_departments(person, organization))
            if not expected:
                continue
            absent = sorted(expected - covered.get(person.person_id, set()))
            if absent:
                missing.append((person, absent))
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC, target_date=target_date)
        results = []
        for person, absent in missing:
            if kind == "t2300":
                message = (
                    f"【最后提醒】您 {date_cn(target_date)} 的工作日志仍未提交，"
                    "距 23:59 截止已不足 1 小时！"
                )
            else:
                message = f"【日志提醒】您 {date_cn(target_date)} 的工作日志还未提交，请尽快填写。"
            names = [
                departments[department_id].name if department_id in departments else department_id
                for department_id in absent
            ]
            message += f"\n缺交部门：{'、'.join(names)}"
            if self.web_base_url:
                message += f"\n填写入口：{self.web_base_url}"
            message += "\n今晚 23:59 截止。"
            results.append(
                self._send(f"{target_date}:REMIND:{person.person_id}:{kind}", person.notify_target(),
                           message, "reminder", target_date, context)
            )
        logs, _ = self.inbox.logs_for_date(target_date, organization)
        self.stats.publish(target_date, organization, logs, kind=kind)
        return {
            "workflow": "worklog",
            "action": "remind_unsubmitted",
            "target_date": target_date.isoformat(),
            "kind": kind,
            "missing": len(missing),
            "messages": [item.model_dump(mode="json") for item in results],
        }

    # ------------------------------------------------------------- 部长晨报

    def morning_report(self, review_date: date) -> dict[str, object]:
        """08:30：给每位部长发昨日提交情况与今日待审批量。"""
        organization = self.organization.get()
        departments = organization.department_map()
        people = organization.person_map()
        submitted_by_dept = self._submitted_by_department(review_date, organization)
        pending_by_evaluator = self._pending_counts(review_date)
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC, target_date=review_date)
        results = []
        for department in organization.departments:
            if not department.minister_id:
                continue
            minister = people.get(department.minister_id)
            if minister is None:
                continue
            expected_ids, submitted_ids, _names = submitted_by_dept.get(
                department.department_id, ([], [], [])
            )
            missing_names = self._missing_names(organization, expected_ids, submitted_ids)
            pending = pending_by_evaluator.get(minister.person_id, 0)
            lines = [
                f"【{department.name}日报 {date_cn(review_date)}】",
                f"昨日提交：应交 {len(expected_ids)} 人，实交 {len(submitted_ids)} 人。",
                f"未交：{'、'.join(missing_names) if missing_names else '无'}。",
                f"今日待审批：{pending} 条（22:30 截止）。",
            ]
            if self.web_base_url:
                lines.append(f"审批入口：{self.web_base_url}")
            results.append(
                self._send(f"{review_date}:MORNING:{department.department_id}",
                           minister.notify_target(), "\n".join(lines), "reminder",
                           review_date, context)
            )
        return {
            "workflow": "worklog",
            "action": "minister_report",
            "review_date": review_date.isoformat(),
            "messages": [item.model_dump(mode="json") for item in results],
        }

    # ------------------------------------------------------------- 部长审批提醒

    def minister_remind(self, review_date: date, *, final: bool) -> dict[str, object]:
        """22:00/22:20：提醒还有未审条目的部长。"""
        organization = self.organization.get()
        people = organization.person_map()
        pending_units = self._pending_units_by_evaluator(review_date)
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC, target_date=review_date)
        results = []
        for evaluator_id, units in pending_units.items():
            evaluator = people.get(evaluator_id)
            if evaluator is None:
                continue
            if final:
                message = (
                    f"【最后提醒】距审批截止（22:30）仅剩 10 分钟，"
                    f"您还有 {len(units)} 条评价未提交！"
                )
            else:
                message = (
                    f"{greeting(evaluator)}今日评价审批还剩 {len(units)} 条未完成，"
                    "22:30 截止。"
                )
            if self.web_base_url:
                message += f"\n审批入口：{self.web_base_url}"
            slot = "final" if final else "early"
            results.append(
                self._send(f"{review_date}:MINISTER_REMIND:{evaluator_id}:{slot}",
                           evaluator.notify_target(), message, "reminder", review_date, context)
            )
        return {
            "workflow": "worklog",
            "action": "minister_remind",
            "review_date": review_date.isoformat(),
            "final": final,
            "messages": [item.model_dump(mode="json") for item in results],
        }

    # ------------------------------------------------------------- 学生反馈

    def student_feedback(self, review_date: date) -> dict[str, object]:
        """22:45（定稿后）：给学生推送昨日日志的最终评价（含日志原文）。"""
        snapshot = self.snapshots.load_snapshot(review_date)
        if snapshot is None:
            return {"workflow": "worklog", "action": "student_feedback",
                    "review_date": review_date.isoformat(), "status": "not_ready",
                    "messages": []}
        organization = snapshot.organization
        people = organization.person_map()
        by_person: dict[str, list[tuple[WorkLog, str]]] = defaultdict(list)
        for log in snapshot.logs:
            text = snapshot.final_evaluations.get(log.log_id)
            if text:
                by_person[log.person_id].append((log, text))
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC, target_date=review_date)
        results = []
        for person_id, entries in sorted(by_person.items()):
            student = people.get(person_id)
            if student is None:
                continue
            body = "\n———\n".join(
                f"日志原文：{_log_original(log)}\n\n{text}" for log, text in entries
            )
            message = f"【日志反馈】您 {date_cn(review_date)} 的工作日志评价：\n{body}"
            if len(message.encode("utf-8")) > _MAX_WECOM_BYTES:
                # 企微文本上限 2048 字节：超限时撤掉原文，保住评价本身。
                body = "\n———\n".join(
                    f"日志原文：（较长，已省略）\n\n{text}" for log, text in entries
                )
                message = f"【日志反馈】您 {date_cn(review_date)} 的工作日志评价：\n{body}"
            results.append(
                self._send(f"{review_date}:FEEDBACK:{person_id}", student.notify_target(),
                           message, "report", review_date, context)
            )
        return {
            "workflow": "worklog",
            "action": "student_feedback",
            "review_date": review_date.isoformat(),
            "messages": [item.model_dump(mode="json") for item in results],
        }

    # ------------------------------------------------------------- 评价督办

    def accountability(self, review_date: date) -> dict[str, object]:
        """22:45（定稿后）：骨干未评价名单发学生所在部门部长，部长未审核名单发总督查。"""
        snapshot = self.snapshots.load_snapshot(review_date)
        if snapshot is None:
            return {"workflow": "worklog", "action": "accountability",
                    "review_date": review_date.isoformat(), "status": "not_ready",
                    "messages": []}
        organization = snapshot.organization
        people = organization.person_map()
        departments = organization.department_map()
        # (部长, 骨干) -> 未评学生名列表；总督查 -> (部长 -> 未审学生名列表)
        backbone_missing: dict[tuple[str, str], list[str]] = defaultdict(list)
        minister_missing: dict[str, list[str]] = defaultdict(list)
        for unit in snapshot.evaluation_units.values():
            if unit.status == UnitStatus.FAILED or not unit.manual_skipped:
                continue
            student = people.get(unit.person_id)
            evaluator = people.get(unit.evaluator_id)
            if student is None or evaluator is None:
                continue
            table = evaluation_table_for(unit, organization)
            if table == MINISTER_TABLE:
                minister_missing[evaluator.person_id].append(student.name)
            else:
                department_id = (unit.department_ids or [""])[0]
                department = departments.get(department_id)
                if department and department.minister_id:
                    key = (department.minister_id, evaluator.person_id)
                    backbone_missing[key].append(student.name)
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC, target_date=review_date)
        results = []
        for (minister_id, backbone_id), students in sorted(backbone_missing.items()):
            minister = people.get(minister_id)
            backbone = people.get(backbone_id)
            if minister is None or backbone is None:
                continue
            message = (
                f"【评价督办】{date_cn(review_date)} 的日志评价已截止，"
                f"骨干 {backbone.name} 尚未评价贵部门学生：{'、'.join(students)}。请关注。"
            )
            results.append(
                self._send(f"{review_date}:ACCOUNT:{minister_id}:{backbone_id}",
                           minister.notify_target(), message, "alert", review_date, context)
            )
        if self.supervisor_userid and minister_missing:
            entries = []
            for evaluator_id, students in sorted(minister_missing.items()):
                evaluator = people.get(evaluator_id)
                if evaluator is not None:
                    entries.append(f"{evaluator.name}：{'、'.join(students)}")
            message = (
                f"【评价督办】{date_cn(review_date)} 的日志评价已截止，"
                f"以下部长未完成审核：\n" + "\n".join(entries)
            )
            results.append(
                self._send(f"{review_date}:ACCOUNT:SUPERVISOR",
                           ("default", self.supervisor_userid), message,
                           "alert", review_date, context)
            )
        return {
            "workflow": "worklog",
            "action": "accountability",
            "review_date": review_date.isoformat(),
            "messages": [item.model_dump(mode="json") for item in results],
        }

    # ------------------------------------------------------------------ 内部

    def _submitted_by_department(self, review_date: date, organization):
        """部门应交/实交名单。

        应交口径与提醒、提交服务一致：只算在该部门担任基层或骨干的在职成员
        （部长自己不交日志，不进应交名单）。
        """
        expected: dict[str, list[str]] = defaultdict(list)
        for department in organization.departments:
            expected[department.department_id] = [
                person.person_id
                for person, _membership in organization.members_in_department(department.department_id)
                if department.department_id in submittable_departments(person, organization)
            ]
        submitted: dict[str, set[str]] = defaultdict(set)
        for item in self.inbox.pending(review_date).values():
            submitted[item.department_id].add(item.person_id)
        result = {}
        for department_id, ids in expected.items():
            done = sorted(set(ids) & submitted.get(department_id, set()))
            result[department_id] = (ids, done, None)
        return result

    def _pending_counts(self, review_date: date) -> dict[str, int]:
        return {
            evaluator_id: len(units)
            for evaluator_id, units in self._pending_units_by_evaluator(review_date).items()
        }

    def _pending_units_by_evaluator(self, review_date: date) -> dict[str, list]:
        snapshot = self.snapshots.load_snapshot(review_date)
        if snapshot is None:
            return {}
        grouped: dict[str, list] = defaultdict(list)
        for unit in snapshot.evaluation_units.values():
            if unit.status in {UnitStatus.WAITING_CONFIRMATION, UnitStatus.CONFIRMED}:
                continue
            if unit.status == UnitStatus.FAILED:
                continue
            grouped[unit.evaluator_id].append(unit)
        return grouped

    @staticmethod
    def _missing_names(organization, expected_ids: list[str], submitted_ids: list[str]) -> list[str]:
        people = organization.person_map()
        names = []
        for person_id in expected_ids:
            if person_id not in set(submitted_ids):
                person = people.get(person_id)
                names.append(person.name if person else person_id)
        return names

    def _send(
        self,
        key: str,
        target: tuple[str, str] | None,
        message: str,
        message_type: Literal["reminder", "report", "alert"],
        target_date: date,
        context: DeliveryContext,
    ) -> DeliveryResult:
        if target is None or not (target[1] or "").strip():
            return DeliveryResult(key=key, status="failed", reason="missing_wecom_userid")
        account, userid = target
        return self.notifications.send(
            NotificationRequest(
                key=key,
                target_date=target_date,
                created_at=self.clock.now(),
                send_date=self.clock.now().date(),
                receive_account=account,
                receive_id=userid,
                message=message,
                workflow="worklog",
                message_type=message_type,
            ),
            context,
        )

