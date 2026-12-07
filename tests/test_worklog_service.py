from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timezone

from recordhub.external.persistence.file_state import FileStateStore
from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.notification import DeliveryResult
from recordhub.internal.organization import Department, Membership, Organization, Person
from recordhub.internal.organization.access import QueryTarget
from recordhub.internal.prompt import GenerationOutcome
from recordhub.internal.worklog import (
    CloudObject,
    LogPromptOutput,
    UnitStatus,
    WorkLog,
)
from recordhub.internal.worklog import query as query_module
from recordhub.internal.worklog.final_evaluation import render_final_evaluation
from recordhub.internal.worklog.policy import WorkLogPolicy
from recordhub.internal.worklog.query import (
    DateRange,
    QueryWorkLogs,
    WorkLogQueryService,
)
from recordhub.internal.worklog.service import WorkLogReviewService
from recordhub.internal.worklog.snapshot import SnapshotBuilder
from recordhub.internal.worklog.units import unit_key

TARGET = date(2026, 11, 10)
TODAY = date(2026, 11, 11)
YESTERDAY = date(2026, 11, 10)


class FixedClock:
    def now(self):
        return datetime(2026, 11, 11, 14, tzinfo=timezone.utc)


class MorningClock:
    """次日 08:00（上海）——日报真正发出的时刻，在 22:30 审核截止之前。"""

    def now(self):
        return datetime(2026, 11, 11, 0, 0, tzinfo=timezone.utc)


class StaticOrganization:
    def __init__(self, organization):
        self.organization = organization

    def get(self):
        return self.organization


class FakeLogs:
    def __init__(self, logs):
        self.logs = logs

    def logs_for_date(self, target_date, organization):
        return list(self.logs), {}

    def logs_in_window(self, start, end, organization):
        return list(self.logs), {}

    def backfill_full_logs(self, logs):
        return None

    def write_final_evaluations(self, snapshot):
        return {}, {}


class FakeEvaluations:
    def publish_ai(self, snapshot):
        return {
            log_id: (f"record-{log_id}", f"evaluation-{log_id}")
            for log_id in snapshot.ai_evaluations
        }, {}

    def human_candidates(self, snapshot):
        return [], {}


class FakeRoster:
    def exists(self, target_date):
        return True

    def save(self, snapshot):
        return None

    def load_organization(self, target_date):
        return None


class FakePrompts:
    def builtin(self, code):
        return "prompt"

    def resolve(self, code, user_id):
        return None


class FakeGenerator:
    def execute(self, **kwargs):
        return LogPromptOutput(positive="肯定", improvement="改进")

    def execute_batch(self, requests):
        return [
            GenerationOutcome(
                key=request.key,
                output=LogPromptOutput(positive="肯定", improvement="改进"),
            )
            for request in requests
        ]


class FakeDocuments:
    def publish(self, specs, existing):
        return {
            spec.key: CloudObject(
                business_key=spec.key,
                token=f"token-{spec.key}",
                url=f"https://docs.example.invalid/{spec.key}",
                content_written=True,
            )
            for spec in specs
        }, {}


class EmptyStore:
    def publish(self, snapshot, objects):
        return {}


class EmptyStatistics:
    def publish(self, target_date, organization, logs):
        return {"status": "complete", "issues": {}, "expected": 0, "written": 0}

    def issues(self, target_date):
        return {}


class FakeNotifications:
    def send(self, request, context):
        return DeliveryResult(key=request.key, status="sent", message_id="message")


class RecordingNotifications:
    def __init__(self):
        self.requests = []

    def send(self, request, context):
        self.requests.append(request)
        return DeliveryResult(key=request.key, status="sent", message_id="message")


def log():
    return WorkLog(
        log_id="L1",
        submitted_at=datetime(2026, 11, 10, 4, tzinfo=timezone.utc),
        person_id="J1",
        progress="进展",
        difficulties="困难",
        reflection="反思",
    )


def organization(minister_wecom_userid="wm"):
    return Organization(
        persons=[
            Person(
                person_id="M1",
                name="部长",
                role="部长",
                department_id="D1",
                wecom_account="corp-b",
                wecom_userid=minister_wecom_userid,
            ),
            Person(
                person_id="B1",
                name="骨干",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
                wecom_userid="wb",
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
        team_leader_id="M1",
    )


def build_service(root, people, notifications, logs=None, clock=None):
    return WorkLogReviewService(
        clock=clock or FixedClock(),
        organization=StaticOrganization(people),
        logs=FakeLogs([log()] if logs is None else logs),
        state=FileStateStore(root),
        evaluations=FakeEvaluations(),
        roster=FakeRoster(),
        prompts=FakePrompts(),
        generator=FakeGenerator(),
        documents=FakeDocuments(),
        reports=EmptyStore(),
        statistics=EmptyStatistics(),
        submissions=None,
        notifications=notifications,
        policy=WorkLogPolicy(
            auto_advance_at="21:50",
        ),
    )


class WorkLogReviewServiceTests(unittest.TestCase):
    def test_start_builds_snapshot_and_completes_documents(self):
        with tempfile.TemporaryDirectory() as root:
            service = build_service(root, organization(), FakeNotifications())
            run = service.start(TARGET)
            snapshot = service.state.load_snapshot(TARGET)
        self.assertEqual(run.status, "COMPLETED")
        self.assertIsNotNone(snapshot)
        self.assertEqual(snapshot.ai_evaluations["L1"].positive_ai, "肯定")
        self.assertIn("2026-11-10:TEAM", snapshot.cloud_objects)


class NotificationAddressTests(unittest.TestCase):
    def test_review_notification_is_addressed_to_the_wecom_userid(self):
        notifications = RecordingNotifications()
        with tempfile.TemporaryDirectory() as root:
            service = build_service(root, organization(), notifications)
            service.start(TARGET)
            result = service.send_notifications(TARGET, "review")
        # 骨干 B1 有基层的日志要评；部长 M1 名下骨干 B1 没交，也收日报看盘面。
        self.assertEqual(["sent", "sent"], [item["status"] for item in result["messages"]])
        self.assertEqual(
            ["2026-11-10:REVIEW:B1:backbone", "2026-11-10:REVIEW:M1:minister"],
            [item.key for item in notifications.requests],
        )
        self.assertEqual(
            ("default", "wb"),
            (notifications.requests[0].receive_account, notifications.requests[0].receive_id),
        )


def submitted(log_id, person_id):
    return WorkLog(
        log_id=log_id,
        submitted_at=datetime(2026, 11, 10, 4, tzinfo=timezone.utc),
        person_id=person_id,
        progress="进展",
        difficulties="困难",
        reflection="反思",
    )


def two_group_organization():
    """部长 M1 带两名骨干；B1、B2 各带一名基层，全部在 D1。"""
    return Organization(
        persons=[
            Person(person_id="M1", name="部长", role="部长", department_id="D1", wecom_userid="wm"),
            Person(person_id="B1", name="骨干甲", role="骨干学生", department_id="D1",
                   leader_id="M1", wecom_userid="wb1"),
            Person(person_id="B2", name="骨干乙", role="骨干学生", department_id="D1",
                   leader_id="M1", wecom_userid="wb2"),
            Person(person_id="J1", name="基层甲", role="基层学生", department_id="D1",
                   leader_id="B1", wecom_userid="wj1"),
            Person(person_id="J2", name="基层乙", role="基层学生", department_id="D1",
                   leader_id="B2", wecom_userid="wj2"),
        ],
        departments=[Department(department_id="D1", name="部门", minister_id="M1")],
        team_leader_id="M1",
    )


def send_daily_reports(people, logs, web_base_url="", start_date=None):
    """生成后发日报，返回 ({收件键: 消息正文}, 发送结果)。"""
    notifications = RecordingNotifications()
    with tempfile.TemporaryDirectory() as root:
        service = build_service(root, people, notifications, logs=logs, clock=MorningClock())
        service.web_base_url = web_base_url
        service.start_date = start_date
        service.start(TARGET)
        result = service.send_notifications(TARGET, "review")
    return {item.key: item.message for item in notifications.requests}, result["messages"]


MINISTER = "2026-11-10:REVIEW:M1:minister"
LEADER = "2026-11-10:DAILY_REPORT:L1"
LEADER_PENDING = "2026-11-10:EVAL_PENDING:L1"


def team_leader_organization():
    """带一位团队负责人的组织：负责人管部长，部长管骨干；另有一个无人可交的部门。"""
    people = two_group_organization()
    people.persons.append(
        Person(person_id="L1", name="黄箐", role="团队负责人", org_office="团队负责人",
               wecom_userid="wl1")
    )
    people.persons.append(
        Person(person_id="M2", name="空部长", role="部长", department_id="D2", wecom_userid="wm2")
    )
    people.departments.append(Department(department_id="D2", name="空部门", minister_id="M2"))
    people.team_leader_id = "L1"
    return people


class TeamLeaderReportTests(unittest.TestCase):
    def test_team_leader_receives_a_summary_of_every_department(self):
        reports, messages = send_daily_reports(
            team_leader_organization(), logs=[], web_base_url="https://w.jxselab.com"
        )
        self.assertIn(LEADER, reports)
        self.assertIn("📋 全员日志日报｜11月10日", reports[LEADER])
        self.assertIn("黄箐老师，以下为昨日全员日志提交情况。", reports[LEADER])
        self.assertIn("应交 4 人｜实交 0 人", reports[LEADER])
        self.assertIn("未交 4 人｜提交率 0%", reports[LEADER])
        self.assertIn("【各部门未交人数】", reports[LEADER])
        self.assertIn("部门：4 人", reports[LEADER])
        # 没有未交人员的部门不列出来。
        self.assertNotIn("空部门", reports[LEADER])
        self.assertNotIn("待评价", reports[LEADER])
        self.assertIn("评价入口：https://w.jxselab.com", reports[LEADER])
        self.assertNotIn("审批", reports[LEADER])

    def test_team_leader_report_lists_missing_people_per_department(self):
        reports, _ = send_daily_reports(
            team_leader_organization(), logs=[submitted("L-B2", "B2")]
        )
        # 实交 1 人、未交 3 人，按部门只说没交多少人。
        self.assertIn("应交 4 人｜实交 1 人", reports[LEADER])
        self.assertIn("未交 3 人｜提交率 25%", reports[LEADER])
        self.assertIn("部门：3 人", reports[LEADER])

    def test_team_leader_gets_a_separate_pending_reviews_notice(self):
        reports, _ = send_daily_reports(
            team_leader_organization(), logs=[submitted("L-B2", "B2")]
        )
        self.assertIn(LEADER_PENDING, reports)
        self.assertEqual(
            "⚠️ 日志评价待办｜11月10日\n黄箐老师，以下部长未完成今日日志评价：部长",
            reports[LEADER_PENDING],
        )

    def test_no_pending_reviews_means_no_pending_notice(self):
        reports, _ = send_daily_reports(team_leader_organization(), logs=[])
        self.assertNotIn(LEADER_PENDING, reports)

    def test_team_leader_without_wecom_account_is_reported_not_sent(self):
        people = team_leader_organization()
        next(p for p in people.persons if p.person_id == "L1").wecom_userid = None
        reports, messages = send_daily_reports(people, logs=[])
        self.assertNotIn(LEADER, reports)
        failed = {item["key"]: item for item in messages if item["status"] != "sent"}
        self.assertIn(LEADER, failed)
        self.assertEqual("missing_wecom_userid", failed[LEADER]["reason"])

    def test_organization_without_team_leader_sends_nothing_extra(self):
        reports, _ = send_daily_reports(two_group_organization(), logs=[])
        self.assertEqual(
            {MINISTER, "2026-11-10:REVIEW:B1:backbone", "2026-11-10:REVIEW:B2:backbone"},
            set(reports),
        )

    def test_team_leader_who_is_also_an_evaluator_gets_one_message(self):
        # 同一人既管部门又挂团队负责人时，不能收到两条。
        people = team_leader_organization()
        leader = next(p for p in people.persons if p.person_id == "L1")
        leader.role = "部长"
        leader.department_id = "D1"
        leader.memberships = [Membership(department_id="D1", role="部长", primary=True)]
        next(p for p in people.persons if p.person_id == "M1").wecom_userid = "wl1"
        reports, _ = send_daily_reports(people, logs=[])
        leader_messages = [key for key in reports if key.endswith(":L1")]
        self.assertEqual(1, len(leader_messages))


class DailyReportRecipientTests(unittest.TestCase):
    def test_days_before_the_system_start_send_no_report(self):
        # 系统正式启用日之前不出日报：上线前一天不该告诉所有人「昨天应交 153 实交 1」。
        reports, messages = send_daily_reports(
            two_group_organization(), logs=[], start_date=date(2026, 11, 11)
        )
        self.assertEqual({}, reports)
        self.assertEqual([], messages)
    def test_leaders_receive_the_report_even_when_nobody_submitted(self):
        # 有下级就该收到昨日盘面：一个都没交，更要让部长、骨干看到名单去催。
        reports, messages = send_daily_reports(two_group_organization(), logs=[])
        self.assertEqual(
            {MINISTER, "2026-11-10:REVIEW:B1:backbone", "2026-11-10:REVIEW:B2:backbone"},
            set(reports),
        )
        self.assertEqual(["sent"] * 3, [item["status"] for item in messages])
        self.assertIn("应交 4 人｜实交 0 人", reports[MINISTER])
        self.assertNotIn("提交率", reports[MINISTER])
        self.assertIn("【待评价骨干 · 0人】\n暂无", reports[MINISTER])
        self.assertIn("应交 1 人｜实交 0 人", reports["2026-11-10:REVIEW:B1:backbone"])
        self.assertIn("基层甲", reports["2026-11-10:REVIEW:B1:backbone"])

    def test_minister_report_shows_whole_department_submission(self):
        reports, _ = send_daily_reports(two_group_organization(), logs=[submitted("L-B2", "B2")])
        self.assertIn("应交 4 人｜实交 1 人", reports[MINISTER])
        self.assertNotIn("提交率", reports[MINISTER])
        self.assertIn("【待评价骨干 · 1人】\n骨干乙", reports[MINISTER])
        # 骨干乙自己交了，但他名下的基层乙没交：骨干版照发。
        self.assertIn("应交 1 人｜实交 0 人", reports["2026-11-10:REVIEW:B2:backbone"])

    def test_daily_report_layout_follows_the_approved_sample(self):
        # 用户 2026-12-07 的样例：统计只留「应交｜实交」，
        # 未提交人员（含分组名单）排在待评价前面；骨干版同构。
        reports, _ = send_daily_reports(
            two_group_organization(), logs=[submitted("L-B2", "B2"), submitted("L-J1", "J1")]
        )
        self.assertEqual(
            "\n".join([
                "📋 部门日志日报｜11月10日",
                "部长老师，以下为昨日部门日志提交情况。",
                "应交 4 人｜实交 2 人",
                "【未提交人员 · 2人】",
                "骨干乙组（1人）：基层乙",
                "部长组（1人）：骨干甲",
                "【待评价骨干 · 1人】",
                "骨干乙",
                "请完成日志评价，并督促未交人员。",
            ]),
            reports[MINISTER],
        )
        self.assertEqual(
            "\n".join([
                "📋 小组日志日报｜11月10日",
                "骨干乙同学，以下为昨日小组日志提交情况。",
                "应交 1 人｜实交 0 人",
                "【未提交人员 · 1人】",
                "基层乙",
                "【待评价日志】",
                "暂无",
                "请督促上述同学提交日志。",
            ]),
            reports["2026-11-10:REVIEW:B2:backbone"],
        )

    def test_minister_report_ends_with_one_call_to_action(self):
        reports, _ = send_daily_reports(two_group_organization(), logs=[])
        self.assertEqual(1, reports[MINISTER].count("请完成日志评价，并督促未交人员。"))

    def test_backbone_without_subordinates_receives_no_report(self):
        # 名下没有应交成员的骨干不收日报，哪怕自己交了日志。
        people = two_group_organization()
        people.persons = [person for person in people.persons if person.person_id != "J1"]
        reports, _ = send_daily_reports(people, logs=[submitted("L-B1", "B1")])
        self.assertEqual(
            {MINISTER, "2026-11-10:REVIEW:B2:backbone"},
            set(reports),
        )

    def test_leader_without_wecom_userid_does_not_stop_other_reports(self):
        people = two_group_organization()
        next(person for person in people.persons if person.person_id == "B1").wecom_userid = None
        reports, messages = send_daily_reports(people, logs=[])
        self.assertEqual({MINISTER, "2026-11-10:REVIEW:B2:backbone"}, set(reports))
        failed = {item["key"]: item for item in messages if item["status"] != "sent"}
        self.assertEqual(["2026-11-10:REVIEW:B1:backbone"], list(failed))
        self.assertEqual("missing_wecom_userid", failed["2026-11-10:REVIEW:B1:backbone"]["reason"])

class FakeQueryLogs:
    """按提交日过滤的日志仓库假件。"""

    def __init__(self, logs):
        self.logs = list(logs)
        self.window = None

    def logs_in_window(self, start, end, organization):
        self.window = (start, end)
        return [
            log
            for log in self.logs
            if start <= log.submitted_at.astimezone(SHANGHAI).date() <= end
        ], {}


class FakeQuerySnapshots:
    def __init__(self, snapshots=None):
        self.by_day = dict(snapshots or {})

    def snapshots(self, start, end):
        return {
            day: snapshot
            for day, snapshot in self.by_day.items()
            if start <= day <= end
        }


class RecordingSnapshots(FakeQuerySnapshots):
    """记录被请求过的窗口，用来钉住「只为有提交的日期取快照」。"""

    def __init__(self, snapshots=None):
        super().__init__(snapshots)
        self.requested = []

    def snapshots(self, start, end):
        self.requested.append((start, end))
        return super().snapshots(start, end)


def query_organization():
    return Organization(
        persons=[
            Person(
                person_id="M1",
                name="部长一",
                role="部长",
                department_id="D1",
                wecom_account="corp-b",
                wecom_userid="wm",
            ),
            Person(
                person_id="B1",
                name="骨干一",
                role="骨干学生",
                department_id="D1",
                leader_id="M1",
                wecom_userid="wb",
            ),
            Person(
                person_id="J1",
                name="基层一",
                role="基层学生",
                department_id="D1",
                leader_id="B1",
            ),
            Person(
                person_id="M2",
                name="部长二",
                role="部长",
                department_id="D2",
            ),
            Person(
                person_id="B2",
                name="骨干二",
                role="骨干学生",
                department_id="D2",
                leader_id="M2",
            ),
            Person(
                person_id="J2",
                name="基层二",
                role="基层学生",
                department_id="D2",
                leader_id="B2",
            ),
        ],
        departments=[
            Department(department_id="D1", name="部门一", minister_id="M1"),
            Department(department_id="D2", name="部门二", minister_id="M2"),
        ],
    )


def build_query_service(*, logs=(), snapshots=None, organization=None, start_date=None):
    return WorkLogQueryService(
        clock=FixedClock(),
        organization=StaticOrganization(organization or query_organization()),
        logs=FakeQueryLogs(logs),
        snapshots=FakeQuerySnapshots(snapshots),
        start_date=start_date,
    )


def submitted_log(log_id, day, person_id="J1"):
    return WorkLog(
        log_id=log_id,
        submitted_at=datetime(day.year, day.month, day.day, 4, tzinfo=timezone.utc),
        person_id=person_id,
        progress="进展",
        difficulties="困难",
        reflection="反思",
    )


class WorkLogQueryServiceTests(unittest.TestCase):
    def test_range_beyond_31_days_is_allowed(self):
        service = build_query_service()
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                range=DateRange(from_=date(2026, 9, 12), to=TODAY),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual({"from": "2026-09-12", "to": "2026-11-11"}, result["range"])

    def test_shortcut_all_starts_at_the_configured_system_start(self):
        # 系统正式启用日之前不算「应交」：2026-11-01 起算，11-11 查就是 11 天。
        service = build_query_service(
            logs=[submitted_log("L-a", date(2026, 11, 3))],
            start_date=date(2026, 11, 1),
        )
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="all"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual({"from": "2026-11-01", "to": "2026-11-11"}, result["range"])
        self.assertEqual(11, result["summary"]["days"])
        self.assertEqual(1, result["summary"]["submitted"])
        self.assertEqual(10, result["summary"]["missing"])

    def test_shortcut_all_without_config_starts_at_the_first_record(self):
        # 没配启用日就退回数据驱动：从最早一条记录算起，不从 2000 年算起。
        service = build_query_service(logs=[submitted_log("L-a", date(2026, 11, 3))])
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="all"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual({"from": "2026-11-03", "to": "2026-11-11"}, result["range"])
        self.assertEqual(9, result["summary"]["days"])
        self.assertEqual(1, result["summary"]["submitted"])
        self.assertEqual(8, result["summary"]["missing"])

    def test_shortcut_all_before_the_system_starts_is_empty_not_an_error(self):
        # 启用日还没到：没有应交的区间，不该报错。
        service = build_query_service(start_date=date(2026, 12, 8))
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="all"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual(0, result["summary"]["days"])
        self.assertEqual(0, result["summary"]["missing"])
        self.assertEqual([], result["items"])

    def test_explicit_range_is_not_affected_by_the_system_start(self):
        service = build_query_service(start_date=date(2026, 11, 1))
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(from_=date(2026, 10, 1), to=date(2026, 10, 31)),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual({"from": "2026-10-01", "to": "2026-10-31"}, result["range"])

    def test_shortcut_all_covers_history(self):
        # 「所有时间」= 从系统启用日（或最早记录）到今天，不是从 2000 年。
        service = build_query_service(logs=[submitted_log("L-a", date(2026, 11, 3))])
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="all"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual({"from": "2026-11-03", "to": "2026-11-11"}, result["range"])
        self.assertEqual(1, len(result["items"]))

    def test_unknown_shortcut_is_range_invalid(self):
        service = build_query_service()
        result = service.query(
            QueryWorkLogs(person_id="M1", range=DateRange(shortcut="tomorrow"))
        )
        self.assertEqual("RANGE_INVALID", result["code"])

    def test_today_submission_listed_as_submitted(self):
        service = build_query_service(logs=[submitted_log("L-today", TODAY)])
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="today"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual(1, len(result["items"]))
        item = result["items"][0]
        self.assertEqual("L-today", item["item_id"])
        self.assertEqual("2026-11-11", item["date"])
        self.assertEqual("submitted", item["status"])
        self.assertEqual("", item["evaluation"])

    def test_finalized_log_has_evaluation_and_status_final(self):
        organization = query_organization()
        log = submitted_log("L1", YESTERDAY)
        snapshot = SnapshotBuilder().build(
            workflow_run_id="R1",
            target_date=YESTERDAY,
            organization=organization,
            logs=[log],
            now=datetime(2026, 11, 10, 8, tzinfo=timezone.utc),
        )
        unit = snapshot.evaluation_units[unit_key("L1", "B1")]
        unit.source = "HUMAN"
        unit.status = UnitStatus.CONFIRMED
        unit.positive_final = "人工肯定"
        unit.improvement_final = "人工改进"
        # 定稿链把评语写回快照的 final_evaluations，只有这一步之后才算「已定稿」。
        snapshot.final_evaluations["L1"] = render_final_evaluation(snapshot, "L1")
        service = build_query_service(
            logs=[log],
            snapshots={YESTERDAY: snapshot},
            organization=organization,
        )
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="yesterday"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual(1, len(result["items"]))
        item = result["items"][0]
        self.assertEqual("2026-11-10", item["date"])
        self.assertEqual("final", item["status"])
        self.assertIn("人工肯定", item["evaluation"])

    def test_pending_evaluation_unit_is_not_reported_as_final(self):
        # 快照在、评价单元还没定稿：评语为空、状态是「已交未定稿」。
        # 注意此时 render_final_evaluation 会吐出「评价生成失败」哨兵，不能拿它当评语。
        organization = query_organization()
        log = submitted_log("L-today", TODAY)
        snapshot = SnapshotBuilder().build(
            workflow_run_id="R-today",
            target_date=TODAY,
            organization=organization,
            logs=[log],
            now=datetime(2026, 11, 11, 8, tzinfo=timezone.utc),
        )
        unit = snapshot.evaluation_units[unit_key("L-today", "B1")]
        self.assertEqual(UnitStatus.PENDING, unit.status)
        service = build_query_service(
            logs=[log],
            snapshots={TODAY: snapshot},
            organization=organization,
        )
        result = service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="today"),
            )
        )
        self.assertEqual("OK", result["code"])
        self.assertEqual(1, len(result["items"]))
        item = result["items"][0]
        self.assertEqual("submitted", item["status"])
        self.assertEqual("", item["evaluation"])

    def test_snapshots_are_only_fetched_for_days_with_submissions(self):
        # 全量窗口不能逐日合成快照：只向快照源要真正有提交的那几天。
        snapshots = RecordingSnapshots()
        service = WorkLogQueryService(
            clock=FixedClock(),
            organization=StaticOrganization(query_organization()),
            logs=FakeQueryLogs(
                [
                    submitted_log("L1", date(2026, 11, 9)),
                    submitted_log("L2", date(2026, 11, 10)),
                ]
            ),
            snapshots=snapshots,
        )
        service.query(
            QueryWorkLogs(
                person_id="M1",
                target=QueryTarget(type="person", name="基层一"),
                range=DateRange(shortcut="all"),
            )
        )
        self.assertEqual(
            [
                (date(2026, 11, 9), date(2026, 11, 9)),
                (date(2026, 11, 10), date(2026, 11, 10)),
            ],
            snapshots.requested,
        )

    def test_out_of_scope_returns_resolver_code(self):
        service = build_query_service()
        result = service.query(
            QueryWorkLogs(
                person_id="J1",
                target=QueryTarget(type="department", name="部门二"),
                range=DateRange(shortcut="all"),
            )
        )
        self.assertEqual("OUT_OF_SCOPE", result["code"])


if __name__ == "__main__":
    unittest.main()
