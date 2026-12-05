from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, cast

from recordhub.composition.schedules import ScheduleConfig
from recordhub.composition.settings import AppSettings
from recordhub.external.clock import SystemClock
from recordhub.external.http.transport import UrllibTransport
from recordhub.external.llm.deepseek_client import DeepSeekClient
from recordhub.external.llm.deepseek_service import PromptService
from recordhub.external.llm.generator import DeepSeekStructuredGenerator
from recordhub.external.persistence.file_state import FileStateStore
from recordhub.external.persistence.mysql_organization import (
    MySqlConnection,
    MySqlOrganizationDirectory,
)
from recordhub.external.persistence.mysql_submissions import MySqlSubmissionInbox
from recordhub.external.persistence.local_workflow_services import BuiltinPrompts, LocalSnapshots, PausedNotifications
from recordhub.external.persistence.mysql_analysis import MySqlAnalysisStore
from recordhub.external.persistence.mysql_worklog_reviews import MySqlWorklogReviews
from recordhub.external.persistence.mysql_workflow_migration import require_workflow_schema
from recordhub.external.scheduler.appointments import AppointmentJournal
from recordhub.external.persistence.periodic import FilePeriodicAnalysisStateStore
from recordhub.external.persistence.roster import FileRosterArchive
from recordhub.external.persistence.submissions import FileAutomationReminderStore
from recordhub.external.scheduler.apscheduler import SchedulerAdapter
from recordhub.external.wecom.client import WeComAccount, WeComClient
from recordhub.external.wecom.delivery import AdminAlertMessenger, WeComNotificationSender
from recordhub.internal.kernel import AppointmentPlan
from recordhub.internal.periodic_analysis import AnalysisSchedule
from recordhub.internal.periodic_analysis.materials import MaterialPreparer
from recordhub.internal.periodic_analysis.planning import plan_periodic_day
from recordhub.internal.periodic_analysis.policy import PeriodicAnalysisPolicy
from recordhub.internal.periodic_analysis.service import PeriodicAnalysisService
from recordhub.internal.periodic_analysis.skills import SkillRunner
from recordhub.internal.organization import OrganizationDirectory
from recordhub.internal.worklog import DailySnapshot
from recordhub.internal.worklog.planning import plan_worklog_day
from recordhub.internal.worklog.policy import WorkLogPolicy
from recordhub.internal.worklog.query import WorkLogQueryService
from recordhub.internal.worklog.review import ReviewPolicy, WorkLogReviewService
from recordhub.internal.worklog.service import WorkLogReviewService as DailyReviewService
from recordhub.internal.worklog.submission import (
    SubmissionPolicy,
    WorkLogSubmissionService,
)
from recordhub.internal.web import WebSignIn, WebTodayService


@dataclass(slots=True)
class WebServices:
    sign_in: WebSignIn
    today: WebTodayService


@dataclass(slots=True)
class Application:
    settings: AppSettings
    schedules: ScheduleConfig
    state: FileStateStore
    organization: OrganizationDirectory
    worklogs: DailyReviewService
    submissions: WorkLogSubmissionService
    queries: WorkLogQueryService
    reviews: WorkLogReviewService
    periodic: PeriodicAnalysisService
    web: WebServices
    scheduler: SchedulerAdapter | None = None

    def handle(self, action: str, payload: dict[str, object]) -> None:
        if action == "worklog.statistics":
            self.worklogs.refresh_submission_statistics(date.fromisoformat(str(payload["target_date"])))
        elif action == "worklog.generate":
            self.worklogs.start(date.fromisoformat(str(payload["target_date"])))
        elif action == "worklog.review":
            self.worklogs.send_notifications(
                date.fromisoformat(str(payload["target_date"])),
                "review",
            )
        elif action == "worklog.merge_reviews":
            self.reviews.merge(date.fromisoformat(str(payload["target_date"])))
        elif action == "worklog.close":
            self.worklogs.finalize_pending_confirmations(
                date.fromisoformat(str(payload["target_date"]))
            )
        elif action == "worklog.send":
            self.worklogs.send_notifications(
                date.fromisoformat(str(payload["target_date"])),
                "report",
            )
        elif action == "periodic.generate":
            kind = str(payload["kind"])
            if kind != "weekly":
                self.periodic.start(kind, date.fromisoformat(str(payload["scheduled_date"])))
        elif action == "periodic.close":
            self.periodic.finalize_due()
        elif action == "prompt.review":
            return
        elif action == "organization.refresh":
            self.organization.refresh()
        elif action == "state.cleanup":
            self.state.cleanup_completed(self.settings.snapshot_retention_days)
        else:
            raise ValueError(f"未知调度动作：{action}")

    def start_background(self) -> None:
        if self.settings.scheduler_enabled and self.scheduler is not None:
            self.scheduler.start()

    def stop_background(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop()


def _worklog_policy(schedules: ScheduleConfig, settings: AppSettings) -> WorkLogPolicy:
    daily = schedules.workflows["workflow1_daily"]
    return WorkLogPolicy(
        run_at=daily.time,
        material_days_ago=int(daily.options.get("material_days_ago", 1)),
        review_merge_at="",
        statistics_scheduled=False,
        auto_advance_at=str(daily.options.get("auto_advance_at", "")),
        notify_at="",
        report_notify_at="",
        llm_retry_interval_minutes=settings.llm_retry_interval_minutes,
        llm_retry_limit=settings.llm_retry_limit,
        batch_limit=settings.llm_batch_size,
    )


def _submission_policy(schedules: ScheduleConfig) -> SubmissionPolicy:
    reminder = schedules.workflows["daily_log_reminder"]
    daily = schedules.workflows["workflow1_daily"]
    return SubmissionPolicy(
        submit_opens_at=str(reminder.options["submit_opens_at"]),
        submit_closes_at=str(reminder.options["submit_closes_at"]),
        archive_at=daily.time,
    )


def _review_policy(schedules: ScheduleConfig) -> ReviewPolicy:
    review = schedules.workflows["workbuddy_review"]
    return ReviewPolicy(
        closes_at=review.time,
        opens_at=str(review.options.get("opens_at", "00:00")),
    )


def _periodic_policy(schedules: ScheduleConfig, settings: AppSettings) -> PeriodicAnalysisPolicy:
    names = {
        "stage": "s04_progress",
        "monthly": "s05_people_suggestions",
    }
    converted: dict[str, AnalysisSchedule] = {}
    for kind, name in names.items():
        source = schedules.workflows[name]
        options = dict(source.options)
        options["run_at"] = source.time
        converted[kind] = AnalysisSchedule(
            enabled=source.enabled,
            schedule_type=cast(
                Literal["daily", "weekly", "monthly", "interval_days"],
                source.schedule_type,
            ),
            options=options,
        )
    return PeriodicAnalysisPolicy(
        schedules=converted,
        confirmation_time="12:00",
        retry_interval_minutes=settings.llm_retry_interval_minutes,
        retry_limit=settings.llm_retry_limit,
    )


def build_application(
    settings: AppSettings,
    schedules: ScheduleConfig,
) -> Application:
    settings.validate()
    clock = SystemClock()
    state = FileStateStore(settings.state_dir, snapshot_model=DailySnapshot)
    mysql_connection = _mysql_connection(settings)
    require_workflow_schema(mysql_connection)
    organization = MySqlOrganizationDirectory(mysql_connection)
    submission_store = MySqlSubmissionInbox(mysql_connection)
    review_policy = _review_policy(schedules)
    evaluation_store = MySqlWorklogReviews(mysql_connection, clock, review_policy.opens_at)
    analysis_store = MySqlAnalysisStore(mysql_connection)
    roster = FileRosterArchive(settings.state_dir)
    snapshots = LocalSnapshots(state, roster, submission_store, evaluation_store)
    prompt_provider = BuiltinPrompts(Path("prompts"))
    transport = UrllibTransport(settings.http_timeout_seconds)
    deepseek = DeepSeekClient(settings.deepseek, transport)
    notifications, wecom_client = build_notifications(settings, transport)
    generator = DeepSeekStructuredGenerator(
        PromptService(deepseek, max_attempts=settings.llm_max_attempts),
        concurrency=settings.llm_concurrency,
    )
    submissions = WorkLogSubmissionService(
        clock=clock, organization=organization, inbox=submission_store, writer=None,
        reminders=FileAutomationReminderStore(settings.state_dir),
        policy=_submission_policy(schedules),
    )
    worklogs = DailyReviewService(
        clock=clock, organization=organization, logs=submission_store, state=state,
        evaluations=evaluation_store, roster=roster,
        prompts=prompt_provider, generator=generator, documents=None, reports=None,
        statistics=None, submissions=None, notifications=notifications,
        policy=_worklog_policy(schedules, settings),
        sync_frozen_drafts=evaluation_store.sync_drafts,
    )
    queries = WorkLogQueryService(
        clock=clock, organization=organization, logs=submission_store,
        snapshots=snapshots, stages=analysis_store, submissions=None,
    )
    reviews = WorkLogReviewService(
        clock=clock, organization=organization, snapshots=state, inbox=None,
        human_evaluations=None, report_drafts=analysis_store, report_confirmations=None,
        direct_logs=evaluation_store, direct_reports=analysis_store,
        policy=review_policy,
    )
    periodic = PeriodicAnalysisService(
        clock=clock, organization=organization, state=FilePeriodicAnalysisStateStore(settings.state_dir),
        preparer=MaterialPreparer(snapshots), runner=SkillRunner(generator, prompt_provider, clock),
        prompts=prompt_provider, generator=generator, results=analysis_store,
        documents=None, notifications=notifications, policy=_periodic_policy(schedules, settings),
    )

    application = Application(
        settings=settings,
        schedules=schedules,
        state=state,
        organization=organization,
        worklogs=worklogs,
        submissions=submissions,
        queries=queries,
        reviews=reviews,
        periodic=periodic,
        web=WebServices(
            sign_in=WebSignIn(organization=organization),
            today=WebTodayService(
                clock=clock,
                organization=organization,
                submissions=submissions,
                reviews=reviews,
            ),
        ),
    )
    if wecom_client is not None and settings.wecom.admin_userid:
        _install_admin_alerts(settings, wecom_client, deepseek, mysql_connection)
    application.scheduler = SchedulerAdapter(
        journal=AppointmentJournal(mysql_connection),
        timezone=schedules.timezone,
        planner=lambda day: _plan_day(application, day),
        handler=application.handle,
    )
    return application


def build_notifications(settings: AppSettings, transport) -> tuple[object, WeComClient | None]:
    """企微主体已配置时启用真实投递，否则保持暂停。"""
    wecom = settings.wecom
    if wecom is None or not wecom.configured:
        return PausedNotifications(), None
    client = WeComClient(
        {
            name: WeComAccount(account.corp_id, account.secret, account.agent_id)
            for name, account in wecom.accounts.items()
        },
        transport,
        base_url=wecom.base_url,
    )
    return WeComNotificationSender(client, settings.state_dir), client


def _install_admin_alerts(settings: AppSettings, wecom_client, deepseek, connection) -> None:
    from recordhub.external.llm.deepseek_client import DeepSeekClient as _Client
    from recordhub.external.observability.alerts import DeepSeekAlertAnalyzer, install_admin_alerts

    assert isinstance(deepseek, _Client)
    messenger = AdminAlertMessenger(wecom_client, settings.wecom.admin_account)
    install_admin_alerts(
        messenger,
        settings.wecom.admin_userid,
        connection=connection,
        suppress_minutes=settings.alert_summary_minutes,
        analyzer=DeepSeekAlertAnalyzer(deepseek) if settings.alert_ai_enabled else None,
        analysis_timeout=settings.alert_analysis_timeout_seconds,
    )


def _mysql_connection(settings: AppSettings) -> MySqlConnection:
    """MySQL 是唯一的事实源：组织、日志暂存、预约与告警都在这里。"""
    if settings.mysql is None or not settings.mysql.configured:
        raise ValueError(
            "未配置组织数据库：请设置 RECORDHUB_MYSQL_HOST / _USER / _DATABASE"
        )
    return MySqlConnection(
        host=settings.mysql.host,
        port=settings.mysql.port,
        user=settings.mysql.user,
        password=settings.mysql.password,
        database=settings.mysql.database,
        charset=settings.mysql.charset,
    )


def _plan_day(application: Application, day: date) -> list[AppointmentPlan]:
    plans = plan_worklog_day(day, _worklog_policy(application.schedules, application.settings))
    plans.append(
        AppointmentPlan(
            key=f"organization.refresh:{day}",
            action="organization.refresh",
            payload={"date": day.isoformat()},
            due_at=_at(day, "00:50"),
        )
    )
    plans.append(
        AppointmentPlan(
            key=f"state.cleanup:{day}",
            action="state.cleanup",
            payload={"date": day.isoformat()},
            due_at=_at(day, "03:30"),
        )
    )
    if application.settings.workflow2_enabled:
        plans.append(AppointmentPlan(
            key=f"periodic.close:{day}", action="periodic.close", payload={}, due_at=_at(day, "23:00"),
        ))
        activation = FilePeriodicAnalysisStateStore(
            application.settings.state_dir
        ).activation(day)
        plans.extend(
            plan_periodic_day(
                day,
                _periodic_policy(application.schedules, application.settings),
                activation_date=activation,
            )
        )
    return plans


def _at(day: date, clock: str):
    from datetime import datetime, time

    from recordhub.internal.kernel import SHANGHAI

    hour, minute = (int(value) for value in clock.split(":", 1))
    return datetime.combine(day, time(hour, minute), SHANGHAI)
