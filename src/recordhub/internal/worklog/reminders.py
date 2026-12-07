"""提交提醒与督办通知：未交成员提醒、评价提醒、学生反馈。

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
from recordhub.internal.worklog.rules import date_cn, greeting, pending_review_units
from recordhub.internal.worklog.submission import submittable_departments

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
        start_date: date | None = None,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.inbox = inbox
        self.notifications = notifications
        self.stats = stats
        self.snapshots = snapshots
        self.web_base_url = web_base_url.rstrip("/")
        # 系统正式启用日：这天之前不提醒，启用日之前的日子不算正式工作日。
        self.start_date = start_date

    # ------------------------------------------------------------- 成员提醒

    def remind_unsubmitted(self, target_date: date, *, kind: str) -> dict[str, object]:
        """22:00/23:00 两轮：给当天还没交日志的人发提醒，并拍提交统计快照。

        缺交按「人 × 部门」判定：应交部门 = 有基层/骨干任职且部门在编；
        只要还有一个应交部门没交，就提醒本人一次并点名缺交部门。
        """
        organization = self.organization.get()
        if self.start_date and target_date < self.start_date:
            # 系统正式启用日之前不提醒：那几天不是正式工作日。
            return {
                "workflow": "worklog",
                "action": "remind_unsubmitted",
                "target_date": target_date.isoformat(),
                "kind": kind,
                "status": "before_system_start",
                "missing": 0,
                "messages": [],
            }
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
                lines = [
                    f"⚠️ 日志提交最后提醒｜{date_cn(target_date)}",
                    "您的今日工作日志仍未提交，距离截止已不足1小时，请尽快完成。",
                ]
            else:
                lines = [
                    f"📝 日志提交提醒｜{date_cn(target_date)}",
                    "您的今日工作日志尚未提交。",
                ]
            expected = set(submittable_departments(person, organization))
            if len(expected) > 1:
                # 跨部门的人才有「哪个部门没交」的概念；单部门只提醒一次就够。
                names = [
                    departments[department_id].name if department_id in departments else department_id
                    for department_id in absent
                ]
                lines.append(f"未交部门：{'、'.join(names)}")
            lines.append("截止时间：今晚 23:59")
            if self.web_base_url:
                lines.append(f"填写入口：{self.web_base_url}")
            message = "\n".join(lines)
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

    # ------------------------------------------------------------- 部长评价提醒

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
                lines = [
                    f"⚠️ 日志评价最后提醒｜{date_cn(review_date)}",
                    f"剩余待评价：{len(units)} 条",
                    "剩余时间：10 分钟",
                    "请于今晚 22:30 前完成评价。",
                ]
            else:
                lines = [
                    f"🔔 日志评价提醒｜{date_cn(review_date)}",
                    f"{greeting(evaluator)}您还有 {len(units)} 条日志评价待完成。",
                    "截止时间：今晚 22:30",
                ]
            if self.web_base_url:
                lines.append(f"评价入口：{self.web_base_url}")
            message = "\n".join(lines)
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
        for unit in pending_review_units(snapshot):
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

