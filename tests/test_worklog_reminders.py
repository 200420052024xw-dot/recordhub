from __future__ import annotations

import unittest
from datetime import date, datetime
from unittest.mock import MagicMock

from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.notification import NotificationRequest
from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.worklog.models import (
    DailySnapshot,
    LogEvaluationState,
    UnitStatus,
    WorkLog,
    WorkLogSubmission,
)
from recordhub.internal.worklog.reminders import WorklogReminderService

REVIEW_DAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 5, 8, 30, tzinfo=SHANGHAI)


def build_organization() -> Organization:
    return Organization(
        persons=[
            Person(person_id="M1", name="王部长", role="部长", department_id="D1", wecom_userid="m1user"),
            Person(person_id="M2", name="李部长", role="部长", department_id="D2", wecom_userid="m2user"),
            Person(person_id="B1", name="张骨干", role="骨干学生", department_id="D1", wecom_userid="b1user"),
            Person(person_id="S1", name="学生甲", role="基层学生", department_id="D1", wecom_userid="s1user"),
            Person(person_id="S2", name="学生乙", role="基层学生", department_id="D1", wecom_userid="s2user"),
            Person(person_id="S3", name="学生丙", role="基层学生", department_id="D2", wecom_userid="s3user"),
        ],
        departments=[
            Department(department_id="D1", name="D1部门", minister_id="M1"),
            Department(department_id="D2", name="D2部门", minister_id="M2"),
        ],
    )


def build_cross_department_organization() -> Organization:
    """提醒用例专用组织：X1 在 D1+D2 有基层任职（应交两个部门），M1 是部长（无应交部门）。"""
    return Organization(
        persons=[
            Person(person_id="M1", name="王部长", role="部长", department_id="D1", wecom_userid="m1user"),
            Person(
                person_id="X1",
                name="学生丁",
                role="基层学生",
                department_id="D1",
                wecom_userid="x1user",
                memberships=[
                    Membership(department_id="D1", role="基层学生", primary=True),
                    Membership(department_id="D2", role="基层学生"),
                ],
            ),
            Person(person_id="S1", name="学生甲", role="基层学生", department_id="D1", wecom_userid="s1user"),
        ],
        departments=[
            Department(department_id="D1", name="D1部门", minister_id="M1"),
            Department(department_id="D2", name="D2部门", minister_id="M1"),
        ],
    )


class FakeNotifications:
    def __init__(self) -> None:
        self.requests: list[NotificationRequest] = []

    def send(self, request, context):
        self.requests.append(request)
        from recordhub.internal.notification import DeliveryResult

        return DeliveryResult(key=request.key, status="sent")


class FakeStats:
    def __init__(self) -> None:
        self.published: list[tuple[date, str]] = []

    def publish(self, target_date, organization, logs, *, kind="final"):
        self.published.append((target_date, kind))
        return {"target_date": target_date.isoformat(), "kind": kind, "written": 0,
                "issues": {}, "status": "ok"}

    def final(self, target_date):
        return {}


class FakeSnapshots:
    def __init__(self, snapshot: DailySnapshot | None) -> None:
        self.snapshot = snapshot

    def load_snapshot(self, target_date):
        return self.snapshot if target_date == REVIEW_DAY else None


def submission(person_id: str, department_id: str, name: str) -> WorkLogSubmission:
    return WorkLogSubmission(
        submission_id=f"{person_id}:{department_id}", person_id=person_id, name=name,
        role="基层学生", department_name=f"{department_id}部门", department_id=department_id,
        target_date=REVIEW_DAY, submitted_at=NOW, progress="进展",
    )


def unit(log_id: str, person_id: str, evaluator_id: str, department_id: str,
         *, manual_skipped: bool = False, status: UnitStatus = UnitStatus.CONFIRMED):
    return LogEvaluationState(
        log_id=log_id, person_id=person_id, evaluator_id=evaluator_id,
        department_ids=[department_id], status=status, manual_skipped=manual_skipped,
    )


def snapshot_with_units(units: list[LogEvaluationState]) -> DailySnapshot:
    organization = build_organization()
    return DailySnapshot(
        workflow_run_id="run-1", target_date=REVIEW_DAY, organization=organization,
        logs=[WorkLog(log_id=f"log{i}", person_id=person_id, department_id="D1",
                      submitted_at=NOW, progress="p", difficulties="d", reflection="r", other="o")
              for i, person_id in enumerate(["S1", "S2", "S3"], start=1)],
        submission_status={}, created_at=NOW, updated_at=NOW,
        evaluation_units={f"{u.log_id}:{u.evaluator_id}": u for u in units},
        final_evaluations={"log1": "教师定稿评价：肯定学生甲。"},
    )


def build_service(*, notifications=None, inbox=None, snapshots=None, organization=None,
                  start_date=None):
    clock = MagicMock()
    clock.now.return_value = NOW
    directory = MagicMock(
        get=lambda: organization if organization is not None else build_organization()
    )
    return WorklogReminderService(
        clock=clock, organization=directory,
        inbox=MagicMock() if inbox is None else inbox,
        notifications=notifications or FakeNotifications(),
        stats=FakeStats(), snapshots=snapshots or FakeSnapshots(None),
        web_base_url="https://w.jxselab.com/recordhub",
        start_date=start_date,
    )


class RemindUnsubmittedTests(unittest.TestCase):
    def test_days_before_the_system_start_are_not_reminded(self):
        # 系统正式启用日之前不是正式工作日：不提醒，否则上线前一天会先敲一次门。
        inbox = MagicMock()
        inbox.pending.return_value = {}
        inbox.logs_for_date.return_value = ([], {})
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, inbox=inbox,
                                organization=build_organization(),
                                start_date=date(2026, 12, 8))
        result = service.remind_unsubmitted(date(2026, 12, 7), kind="t2200")
        self.assertEqual([], notifications.requests)
        self.assertEqual("before_system_start", result["status"])

    def test_only_missing_members_are_reminded_and_stats_snapshot_is_taken(self):
        inbox = MagicMock()
        inbox.pending.return_value = {"S1:D1": submission("S1", "D1", "学生甲")}
        inbox.logs_for_date.return_value = ([], {})
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, inbox=inbox)
        result = service.remind_unsubmitted(REVIEW_DAY, kind="t2200")
        notified = {request.receive_id for request in notifications.requests}
        # S2 未交 → 提醒；B1/S3 也没交但同样应被提醒（有基层/骨干任职的在职成员）；
        # 部长无应交部门 → 不提醒；无 userid 的人跳过
        self.assertIn("s2user", notified)
        self.assertIn("b1user", notified)
        self.assertNotIn("m1user", notified)
        self.assertNotIn("m2user", notified)
        content = {request.receive_id: request.message for request in notifications.requests}
        self.assertIn("尚未提交", content["s2user"])
        self.assertIn("填写入口：https://w.jxselab.com/recordhub", content["s2user"])
        self.assertEqual("t2200", result["kind"])
        self.assertEqual(3, result["missing"])  # B1/S2/S3 未交（部长不算应交）
        self.assertIn((REVIEW_DAY, "t2200"), service.stats.published)

    def test_final_round_uses_last_call_wording(self):
        inbox = MagicMock()
        inbox.pending.return_value = {}
        inbox.logs_for_date.return_value = ([], {})
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, inbox=inbox)
        service.remind_unsubmitted(REVIEW_DAY, kind="t2300")
        message = next(r.message for r in notifications.requests if r.receive_id == "s2user")
        self.assertIn("最后提醒", message)
        self.assertEqual("reminder", next(
            r.message_type for r in notifications.requests if r.receive_id == "s2user"))

    def test_cross_department_person_reminded_for_missing_department(self):
        # X1 应交 D1+D2，今天只交了 D1 → 仍然提醒，并点名缺交的 D2
        inbox = MagicMock()
        inbox.pending.return_value = {"X1:D1": submission("X1", "D1", "学生丁")}
        inbox.logs_for_date.return_value = ([], {})
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, inbox=inbox,
                                organization=build_cross_department_organization())
        result = service.remind_unsubmitted(REVIEW_DAY, kind="t2200")
        sent = [request for request in notifications.requests if request.receive_id == "x1user"]
        self.assertEqual(1, len(sent))  # 一人一条消息
        message = sent[0].message
        self.assertIn("未交部门：D2部门", message)
        self.assertNotIn("未交部门：D1部门", message)
        self.assertLess(message.index("未交部门"), message.index("截止时间：今晚 23:59"))
        self.assertEqual(2, result["missing"])  # X1 缺 D2、S1 缺 D1（按人计）

    def test_single_department_submitter_not_reminded(self):
        # S1 只有一个应交部门且已交 → 不提醒
        inbox = MagicMock()
        inbox.pending.return_value = {"S1:D1": submission("S1", "D1", "学生甲")}
        inbox.logs_for_date.return_value = ([], {})
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, inbox=inbox,
                                organization=build_cross_department_organization())
        result = service.remind_unsubmitted(REVIEW_DAY, kind="t2200")
        notified = {request.receive_id for request in notifications.requests}
        self.assertNotIn("s1user", notified)
        self.assertEqual(1, result["missing"])  # 只剩 X1 缺 D2

    def test_person_without_submittable_roles_not_reminded(self):
        # 部长没有基层/骨干任职 → 没有应交部门 → 不提醒
        inbox = MagicMock()
        inbox.pending.return_value = {}
        inbox.logs_for_date.return_value = ([], {})
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, inbox=inbox,
                                organization=build_cross_department_organization())
        result = service.remind_unsubmitted(REVIEW_DAY, kind="t2200")
        notified = {request.receive_id for request in notifications.requests}
        self.assertNotIn("m1user", notified)
        self.assertEqual(2, result["missing"])  # X1 缺 D1+D2，S1 缺 D1


class MinisterRemindTests(unittest.TestCase):
    def test_notifications_use_evaluation_wording(self):
        # 2026-12-07 用户拍板：统一用「评价」，不再用「审批」。
        snapshot = snapshot_with_units([
            unit("log1", "S1", "M1", "D1", status=UnitStatus.WAITING_CONFIRMATION),
        ])
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, snapshots=FakeSnapshots(snapshot))
        service.minister_remind(REVIEW_DAY, final=False)
        service.minister_remind(REVIEW_DAY, final=True)
        messages = [request.message for request in notifications.requests]
        self.assertEqual(2, len(messages))
        for message in messages:
            self.assertNotIn("审批", message)
            self.assertNotIn("审核", message)
        self.assertIn("🔔 日志评价提醒｜", messages[0])
        self.assertIn("⚠️ 日志评价最后提醒｜", messages[1])
        self.assertIn("您还有 1 条日志评价待完成", messages[0])
        self.assertIn("剩余待评价：1 条", messages[1])
        self.assertIn("截止时间：今晚 22:30", messages[0])
        self.assertIn("请于今晚 22:30 前完成评价。", messages[1])
        self.assertIn("评价入口：", messages[0])

    def test_evaluator_is_reminded_while_awaiting_confirmation(self):
        # 生产实况：01:00 跑完后，有人工评价人的单元都是 WAITING_CONFIRMATION
        # （AI 已出、等人确认）。这就是「还等着这条评价」，必须提醒。
        snapshot = snapshot_with_units([
            unit("log1", "S1", "M1", "D1", status=UnitStatus.WAITING_CONFIRMATION),
        ])
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, snapshots=FakeSnapshots(snapshot))
        service.minister_remind(REVIEW_DAY, final=False)
        self.assertEqual(1, len(notifications.requests))
        self.assertEqual("m1user", notifications.requests[0].receive_id)
        self.assertIn("您还有 1 条日志评价待完成", notifications.requests[0].message)

    def test_confirmed_units_are_not_reminded(self):
        snapshot = snapshot_with_units([
            unit("log1", "S1", "M1", "D1", status=UnitStatus.CONFIRMED),
        ])
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, snapshots=FakeSnapshots(snapshot))
        service.minister_remind(REVIEW_DAY, final=False)
        self.assertEqual([], notifications.requests)

    def test_only_evaluators_with_pending_units_are_reminded(self):
        snapshot = snapshot_with_units([
            unit("log1", "S1", "M1", "D1", status=UnitStatus.PENDING),    # M1 未审
            unit("log2", "S2", "B1", "D1", status=UnitStatus.WAITING_CONFIRMATION),  # B1 待确认
            unit("log3", "S3", "M2", "D2", status=UnitStatus.PENDING),    # M2 未审
            unit("log4", "S1", "M2", "D2", status=UnitStatus.CONFIRMED),  # 已定稿，不算
        ])
        notifications = FakeNotifications()
        service = build_service(notifications=notifications,
                                snapshots=FakeSnapshots(snapshot))
        result = service.minister_remind(REVIEW_DAY, final=False)
        notified = {r.receive_id for r in notifications.requests}
        self.assertEqual({"m1user", "m2user", "b1user"}, notified)
        m1_message = next(r.message for r in notifications.requests if r.receive_id == "m1user")
        self.assertIn("您还有 1 条日志评价待完成", m1_message)
        self.assertFalse(result["final"])

    def test_final_round_warns_about_ten_minutes(self):
        snapshot = snapshot_with_units([unit("log1", "S1", "M1", "D1", status=UnitStatus.PENDING)])
        notifications = FakeNotifications()
        service = build_service(notifications=notifications,
                                snapshots=FakeSnapshots(snapshot))
        service.minister_remind(REVIEW_DAY, final=True)
        message = notifications.requests[0].message
        self.assertIn("剩余时间：10 分钟", message)


class StudentFeedbackTests(unittest.TestCase):
    def test_final_evaluation_text_is_sent_to_the_author(self):
        snapshot = snapshot_with_units([])
        notifications = FakeNotifications()
        service = build_service(notifications=notifications,
                                snapshots=FakeSnapshots(snapshot))
        result = service.student_feedback(REVIEW_DAY)
        sent = {r.receive_id: r.message for r in notifications.requests}
        self.assertIn("教师定稿评价：肯定学生甲。", sent["s1user"])
        self.assertEqual("report", notifications.requests[0].message_type)
        self.assertEqual("sent", result["messages"][0]["status"])

    def test_without_snapshot_nothing_is_sent(self):
        notifications = FakeNotifications()
        service = build_service(notifications=notifications, snapshots=FakeSnapshots(None))
        result = service.student_feedback(REVIEW_DAY)
        self.assertEqual("not_ready", result["status"])
        self.assertEqual([], notifications.requests)


if __name__ == "__main__":
    unittest.main()
