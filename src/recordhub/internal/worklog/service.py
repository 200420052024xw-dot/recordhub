from __future__ import annotations

from collections.abc import Callable

from collections import defaultdict
from datetime import date, timedelta
from typing import Literal

from recordhub.internal.kernel import Clock
from recordhub.internal.notification import (
    DeliveryContext,
    DeliveryMode,
    DeliveryResult,
    NotificationRequest,
    NotificationSender,
)
from recordhub.internal.organization import Membership, OrganizationDirectory
from recordhub.internal.prompt import (
    GenerationError,
    GenerationRequest,
    PromptProvider,
    PromptSelection,
    StructuredGenerator,
)
from recordhub.internal.worklog.models import (
    CloudObject,
    DailySnapshot,
    LogEvaluationState,
    LogPromptInput,
    LogPromptOutput,
    UnitStatus,
    WorkLog,
    WorkLogRun,
    WorkflowStatus,
)
from recordhub.internal.worklog.policy import WorkLogPolicy
from recordhub.internal.worklog.ports import (
    DocumentPublisher,
    EvaluationStore,
    ReportIndexStore,
    RosterArchive,
    SubmissionStatisticsStore,
    WorkLogRepository,
    WorkLogStateStore,
    WorkLogSubmissionGateway,
)
from recordhub.internal.worklog.reporting import DailyReportBuilder
from recordhub.internal.worklog.rules import (
    FAILED_EVALUATION_TEXT,
    UNPARSED_IMPROVEMENT,
    choose_latest_human_evaluations,
    date_cn,
    deadline,
    evaluator_members,
    evaluator_scopes,
    greeting,
    pending_review_units,
    review_day_datetime,
    timestamp_text,
)
from recordhub.internal.organization.rules import ROLE_BACKBONE, ROLE_BASIC
from recordhub.internal.worklog.snapshot import SnapshotBuilder
from recordhub.internal.worklog.submission import submittable_departments
from recordhub.internal.worklog.units import evaluation_table_for


class WorkLogReviewService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        logs: WorkLogRepository,
        state: WorkLogStateStore,
        evaluations: EvaluationStore,
        roster: RosterArchive,
        prompts: PromptProvider,
        generator: StructuredGenerator,
        documents: DocumentPublisher | None,
        reports: ReportIndexStore | None,
        statistics: SubmissionStatisticsStore | None,
        submissions: WorkLogSubmissionGateway | None,
        notifications: NotificationSender,
        policy: WorkLogPolicy,
        sync_frozen_drafts: Callable[[DailySnapshot], None] | None = None,
        web_base_url: str = "",
        start_date: date | None = None,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.logs = logs
        self.state = state
        self.evaluations = evaluations
        self.roster = roster
        self.prompts = prompts
        self.generator = generator
        self.documents = documents
        self.reports = reports
        self.statistics = statistics
        self.submissions = submissions
        self.notifications = notifications
        self.policy = policy
        self.sync_frozen_drafts = sync_frozen_drafts
        self.web_base_url = web_base_url.rstrip("/")
        # 系统正式启用日：这天之前不出日报，启用日之前的日子不算正式工作日。
        self.start_date = start_date

    def start(self, target_date: date) -> WorkLogRun:
        run = self.state.get_or_create_run(target_date)
        if run.status == WorkflowStatus.COMPLETED.value:
            return run
        if self._deadline_passed(target_date) and self.state.load_snapshot(target_date):
            self.finalize_pending_confirmations(target_date)
            return self.state.load_run(target_date) or run
        try:
            snapshot = self.state.load_snapshot(target_date)
            if snapshot is not None and not self.roster.exists(target_date):
                self.roster.save(snapshot)
            pending_issues = self._flush_submissions(target_date)
            if snapshot is None:
                self.state.set_status(target_date, WorkflowStatus.SNAPSHOT_BUILDING.value)
                organization = self.organization.get()
                if organization.anomalies:
                    raise ValueError("组织关系异常：" + "；".join(organization.anomalies))
                logs, read_issues = self.logs.logs_for_date(target_date, organization)
                self.logs.backfill_full_logs(logs)
                snapshot = SnapshotBuilder().build(
                    workflow_run_id=run.workflow_run_id,
                    target_date=target_date,
                    organization=organization,
                    logs=logs,
                    now=self.clock.now(),
                )
                self.state.save_snapshot(snapshot)
                self.roster.save(snapshot)
                self.state.set_status(target_date, WorkflowStatus.SNAPSHOT_READY.value)
                for key, reason in {**read_issues, **pending_issues}.items():
                    self._record_issue(target_date, key, reason)
            if self.sync_frozen_drafts is not None:
                self._publish_ai(target_date)
            self._process_logs(target_date)
            self._publish_ai(target_date)
            self._reconcile_human(target_date)
            if self._deadline_passed(target_date):
                self.finalize_pending_confirmations(target_date)
            else:
                self.advance(target_date)
            return self.state.load_run(target_date) or run
        except Exception as exc:
            self.state.set_status(
                target_date,
                WorkflowStatus.FAILED.value,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise

    def resume(self, target_date: date) -> WorkLogRun:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is not None:
            self._reset_failed(snapshot)
            self.state.save_snapshot(snapshot)
        return self.start(target_date)

    def refresh_submission_statistics(self, target_date: date) -> dict[str, object]:
        if self.statistics is None:
            return {
                "target_date": str(target_date),
                "status": "disabled",
                "expected": 0,
                "written": 0,
                "issues": {},
                "notices": {},
            }
        snapshot = self.state.load_check_snapshot(target_date)
        organization = snapshot.organization if snapshot else self.organization.get()
        logs, read_issues = self.logs.logs_for_date(target_date, organization)
        if self.submissions is not None:
            logs = [
                *logs,
                *[
                    WorkLog(
                        log_id=item.submission_id,
                        person_id=item.person_id,
                        submitted_at=item.submitted_at,
                        progress=item.progress,
                        difficulties=item.difficulties,
                        reflection=item.reflection,
                        other=item.other,
                    )
                    for item in self.submissions.pending(target_date).values()
                ],
            ]
        result = self.statistics.publish(target_date, organization, logs)
        result_issues = result.get("issues", {})
        issues = dict(result_issues) if isinstance(result_issues, dict) else {}
        issues.update(
            {
                key: reason
                for key, reason in read_issues.items()
                if not key.endswith((":superseded", ":outside-window"))
            }
        )
        result["issues"] = issues
        result["notices"] = {
            key: reason
            for key, reason in read_issues.items()
            if key.endswith(":outside-window")
        }
        if issues:
            result["status"] = "partial"
        return result

    def _flush_submissions(self, target_date: date) -> dict[str, str]:
        if self.submissions is None:
            return {}
        _, issues = self.submissions.flush(target_date)
        return issues

    def _record_issue(self, target_date: date, key: str, reason: str) -> None:
        def mutate(snapshot: DailySnapshot) -> bool:
            if key in snapshot.issues:
                return False
            snapshot.issues[key] = reason
            return True

        self.state.update_snapshot(target_date, mutate)

    def _reset_failed(self, snapshot: DailySnapshot) -> None:
        for state in snapshot.ai_evaluations.values():
            if state.status == UnitStatus.FAILED:
                state.status = UnitStatus.PENDING
                state.error = None
                state.retry_after = None
        for unit in snapshot.evaluation_units.values():
            if unit.status == UnitStatus.FAILED:
                unit.status = UnitStatus.PENDING
                unit.error = None

    def _process_logs(self, target_date: date) -> None:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            raise ValueError(f"{target_date} 缺少快照")
        pending = [
            log_id
            for log_id, state in snapshot.ai_evaluations.items()
            if state.status in {UnitStatus.PENDING, UnitStatus.RUNNING}
        ][: self.policy.batch_limit]
        if not pending:
            return
        self.state.set_status(target_date, WorkflowStatus.LOGS_RUNNING.value)
        builtin = self.prompts.builtin("S01").strip()
        if not builtin:
            raise ValueError("S01 Prompt 为空")
        logs = {log.log_id: log for log in snapshot.logs}
        units_by_log: dict[str, list] = defaultdict(list)
        for unit in snapshot.evaluation_units.values():
            units_by_log[unit.log_id].append(unit)

        requests: list[GenerationRequest] = []
        selected_by_log: dict[str, PromptSelection | None] = {}
        evaluator_by_log: dict[str, str] = {}
        for log_id in pending:
            evaluator_id = self._prompt_evaluator(snapshot, units_by_log.get(log_id, []))
            evaluator_by_log[log_id] = evaluator_id
            selected = (
                self.prompts.resolve("S01", evaluator_id) if evaluator_id else None
            )
            selected_by_log[log_id] = selected
            log = logs[log_id]
            requests.append(
                GenerationRequest(
                    key=log_id,
                    prompt_code="LOG",
                    template=selected.template if selected else builtin,
                    input_data=LogPromptInput(
                        target_date=target_date,
                        person_id=log.person_id,
                        log_id=log_id,
                        log=log.content(),
                    ),
                    output_model=LogPromptOutput,
                )
            )
        outcomes = {outcome.key: outcome for outcome in self.generator.execute_batch(requests)}
        for log_id in pending:
            outcome = outcomes.get(log_id)
            selected = selected_by_log[log_id]
            output = outcome.output if outcome else None
            error = outcome.error if outcome else GenerationError("生成结果缺失")
            if error is not None and selected is not None:
                fallback = self.generator.execute(
                    prompt_code="LOG",
                    template=builtin,
                    input_data=requests[pending.index(log_id)].input_data,
                    output_model=LogPromptOutput,
                )
                output = fallback
                error = None
                selected = None
            self._save_ai_outcome(
                target_date,
                snapshot,
                log_id,
                output,
                error,
                selected,
                bool(units_by_log.get(log_id)),
            )

    def _prompt_evaluator(self, snapshot: DailySnapshot, units: list) -> str:
        if not units:
            return ""
        evaluator_ids = {unit.evaluator_id for unit in units}
        person = snapshot.organization.person_map().get(units[0].person_id)
        if person is not None:
            for membership in person.membership_list():
                if membership.primary and membership.leader_id in evaluator_ids:
                    return membership.leader_id or ""
        return min(evaluator_ids)

    def _save_ai_outcome(
        self,
        target_date: date,
        snapshot: DailySnapshot,
        log_id: str,
        output: LogPromptOutput | None,
        error: GenerationError | None,
        selected: PromptSelection | None,
        has_units: bool,
    ) -> None:
        now = self.clock.now()

        def mutate(item: DailySnapshot) -> None:
            state = item.ai_evaluations[log_id]
            if error is None and output is not None:
                state.positive_ai = output.positive
                state.improvement_ai = output.improvement
                state.prompt_source = "TABLE" if selected else "BUILTIN"
                state.prompt_record_id = selected.record_id if selected else None
                state.status = (
                    UnitStatus.WAITING_CONFIRMATION
                    if has_units
                    else UnitStatus.CONFIRMED
                )
                state.evaluated_at = review_day_datetime(target_date)
                state.ai_evaluated_at = state.evaluated_at
                state.error = None
                state.fallback = ""
                state.retry_after = None
                for unit in item.evaluation_units.values():
                    if unit.log_id != log_id:
                        continue
                    if unit.status in {UnitStatus.PENDING, UnitStatus.RUNNING}:
                        unit.status = state.status
                        unit.error = None
                return
            raw_output = str(error.details.get("raw_output", "")) if error else ""
            if error is not None and error.code == "unparsed_output" and raw_output:
                state.positive_ai = raw_output
                state.improvement_ai = UNPARSED_IMPROVEMENT
                state.fallback = "unparsed"
                state.status = (
                    UnitStatus.WAITING_CONFIRMATION
                    if has_units
                    else UnitStatus.CONFIRMED
                )
                state.error = None
            else:
                state.error = error.message if error else "生成失败"
                if (
                    error is not None
                    and error.retryable
                    and state.retry_count < self.policy.llm_retry_limit
                ):
                    state.retry_count += 1
                    state.retry_after = now + timedelta(
                        minutes=self.policy.llm_retry_interval_minutes
                    )
                    state.status = UnitStatus.PENDING
                else:
                    state.positive_ai = FAILED_EVALUATION_TEXT
                    state.improvement_ai = FAILED_EVALUATION_TEXT
                    state.fallback = "failed"
                    state.status = UnitStatus.FAILED
            for unit in item.evaluation_units.values():
                if unit.log_id == log_id and unit.status in {
                    UnitStatus.PENDING,
                    UnitStatus.RUNNING,
                }:
                    unit.status = state.status
                    unit.error = state.error

        self.state.update_snapshot(target_date, mutate)

    def _publish_ai(self, target_date: date) -> None:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            raise ValueError(f"{target_date} 缺少快照")
        mapped, issues = self.evaluations.publish_ai(snapshot)
        for key, reason in issues.items():
            self._record_issue(target_date, key, reason)

        def mutate(item: DailySnapshot) -> None:
            for log_id, (record_id, evaluation_id) in mapped.items():
                state = item.ai_evaluations.get(log_id)
                if state is not None:
                    state.record_id = record_id
                    state.evaluation_id = evaluation_id
            item.evaluations_published = all(
                state.status not in {UnitStatus.PENDING, UnitStatus.RUNNING}
                for state in item.ai_evaluations.values()
            )

        self.state.update_snapshot(target_date, mutate)

    def _reconcile_human(self, target_date: date) -> int:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            raise ValueError(f"{target_date} 缺少快照，不能核对人工评价")
        if not snapshot.evaluations_published and self.sync_frozen_drafts is None:
            return 0
        candidates, issues = self.evaluations.human_candidates(snapshot)
        for key, reason in issues.items():
            self._record_issue(target_date, key, reason)
        selected, superseded = choose_latest_human_evaluations(candidates)
        for key, dropped in superseded.items():
            kept = selected[key]
            self._record_issue(
                target_date,
                f"unit:{key}:human-conflict",
                f"评价单元 {key} 有多条内容不同的人工评价，按「评价时间最新一条」采用 "
                f"{kept.record_id}（{timestamp_text(kept.submitted_at)}），忽略 "
                + "、".join(
                    f"{item.record_id}（{timestamp_text(item.submitted_at)}）"
                    for item in dropped
                ),
            )
        accepted = 0
        now = self.clock.now()

        def mutate(item: DailySnapshot) -> None:
            nonlocal accepted
            for key, choice in selected.items():
                evaluation = choice.evaluation
                unit = item.evaluation_units.get(key)
                if unit is None:
                    continue
                if (
                    unit.source == "HUMAN"
                    and unit.positive_final == evaluation.positive
                    and unit.improvement_final == evaluation.improvement
                ):
                    continue
                progress = item.evaluators.get(evaluation.evaluator_id)
                if progress is not None and progress.closed:
                    continue
                unit.positive_final = evaluation.positive
                unit.improvement_final = evaluation.improvement
                unit.source = "HUMAN"
                unit.status = UnitStatus.CONFIRMED
                unit.evaluated_at = now
                unit.confirmed_at = now
                unit.error = None
                unit.fallback = ""
                accepted += 1

        self.state.update_snapshot(target_date, mutate)
        return accepted

    def _deadline_passed(self, target_date: date) -> bool:
        value = deadline(target_date, self.policy.auto_advance_at)
        return value is not None and self.clock.now() >= value

    def _close_remaining(self, target_date: date) -> int:
        count = 0
        now = self.clock.now()

        def mutate(snapshot: DailySnapshot) -> None:
            nonlocal count
            for unit in snapshot.evaluation_units.values():
                if unit.status == UnitStatus.FAILED:
                    continue
                if unit.status not in {
                    UnitStatus.WAITING_CONFIRMATION,
                    UnitStatus.CONFIRMED,
                }:
                    raise ValueError(f"日志 {unit.log_id} 尚无有效 AI 评价")
                if unit.status != UnitStatus.CONFIRMED:
                    unit.status = UnitStatus.CONFIRMED
                    unit.confirmed_at = now
                    if unit.source != "HUMAN":
                        unit.manual_skipped = True
                    count += 1
            for progress in snapshot.evaluators.values():
                progress.closed = True

        self.state.update_snapshot(target_date, mutate)
        return count

    def write_final_evaluations(self, target_date: date) -> dict[str, object]:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            raise ValueError(f"{target_date} 缺少快照，不能写回最终评价")
        written, issues = self.logs.write_final_evaluations(snapshot)
        now = self.clock.now()

        def mutate(item: DailySnapshot) -> None:
            item.final_evaluations.update(written)
            for log_id in written:
                item.final_evaluations_written_at[log_id] = now

        if written:
            self.state.update_snapshot(target_date, mutate)
        for key, reason in issues.items():
            self._record_issue(target_date, key, reason)
        return {
            "target_date": target_date.isoformat(),
            "written": len(written),
            "issues": issues,
        }

    def finalize_pending_confirmations(self, target_date: date) -> dict[str, object]:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            return {
                "target_date": target_date.isoformat(),
                "human_confirmed": 0,
                "auto_confirmed": 0,
                "errors": [{"error": "missing_snapshot"}],
                "status": "not_ready",
            }
        if self.policy.auto_advance_at and not self._deadline_passed(target_date):
            return {
                "target_date": str(target_date),
                "human_confirmed": 0,
                "auto_confirmed": 0,
                "errors": [],
                "status": "waiting",
            }
        human = 0
        auto = 0
        stage = "reconcile_human"
        try:
            if not all(progress.closed for progress in snapshot.evaluators.values()):
                human = self._reconcile_human(target_date)

            def fill_errors(item: DailySnapshot) -> None:
                for state in item.ai_evaluations.values():
                    if state.status in {
                        UnitStatus.PENDING,
                        UnitStatus.RUNNING,
                        UnitStatus.FAILED,
                    }:
                        state.status = UnitStatus.WAITING_CONFIRMATION
                        state.positive_ai = "生成错误：" + (state.error or "截止前未生成评价")
                        state.improvement_ai = "生成错误：评价缺失"
                        state.fallback = "failed"
                        state.retry_after = None
                for unit in item.evaluation_units.values():
                    if unit.status in {
                        UnitStatus.PENDING,
                        UnitStatus.RUNNING,
                        UnitStatus.FAILED,
                    }:
                        unit.status = UnitStatus.WAITING_CONFIRMATION
                        unit.fallback = "failed"
                item.evaluations_published = True

            self.state.update_snapshot(target_date, fill_errors)
            if self.sync_frozen_drafts is not None:
                self.state.update_snapshot(target_date, self.sync_frozen_drafts)
            stage = "close_remaining"
            auto = self._close_remaining(target_date)
            stage = "write_final_evaluations"
            final = self.write_final_evaluations(target_date)
            stage = "advance_documents_reports"
            self.advance(target_date)
            return {
                "target_date": target_date.isoformat(),
                "human_confirmed": human,
                "auto_confirmed": auto,
                "final_written": final["written"],
                "errors": [],
            }
        except Exception as exc:
            self.state.set_status(
                target_date,
                WorkflowStatus.FAILED.value,
                error=f"stage={stage} {type(exc).__name__}: {exc}",
            )
            return {
                "target_date": target_date.isoformat(),
                "human_confirmed": human,
                "auto_confirmed": auto,
                "errors": [{"error": str(exc), "stage": stage}],
            }

    def advance(self, target_date: date) -> dict[str, object]:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            raise ValueError(f"{target_date} 缺少快照")
        if self.documents is None or self.reports is None:
            status = WorkflowStatus.COMPLETED if self._deadline_passed(target_date) else WorkflowStatus.WAITING_EVALUATIONS
            self.state.set_status(target_date, status.value)
            return {"target_date": target_date.isoformat(), "documents": [], "issues": {}}
        specs = DailyReportBuilder().build(snapshot)
        objects, document_issues = self.documents.publish(specs, snapshot.cloud_objects)
        report_issues = self.reports.publish(snapshot, objects)

        def mutate(item: DailySnapshot) -> None:
            item.cloud_objects.update(objects)
            item.issues.update(document_issues)
            item.issues.update(report_issues)

        self.state.update_snapshot(target_date, mutate)
        if f"{target_date}:TEAM" in objects:
            self.state.set_status(target_date, WorkflowStatus.COMPLETED.value)
        else:
            self.state.set_status(target_date, WorkflowStatus.WAITING_EVALUATIONS.value)
        return {
            "target_date": target_date.isoformat(),
            "documents": sorted(objects),
            "issues": {**document_issues, **report_issues},
        }

    def send_notifications(
        self,
        target_date: date,
        message_type: str = "all",
        *,
        context: DeliveryContext | None = None,
    ) -> dict[str, object]:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            raise LookupError(f"{target_date} 没有当日快照")
        context = context or DeliveryContext(
            mode=DeliveryMode.MANUAL,
            target_date=target_date,
        )
        results: list[DeliveryResult] = []
        if self.start_date and target_date < self.start_date:
            # 系统正式启用日之前不出日报：那几天不是正式工作日。
            return {
                "workflow": "worklog",
                "target_date": target_date.isoformat(),
                "status": "before_system_start",
                "messages": [],
            }
        if message_type in {"all", "review"}:
            if snapshot.evaluations_published:
                results.extend(self._notify_evaluators(snapshot, context))
            else:
                results.append(
                    DeliveryResult(
                        key="review",
                        status="not_ready",
                        reason="evaluations_not_ready",
                    )
                )
        if message_type == "report":
            # 日报发布通知暂时停用（2026-12-06 决定）：部门/团队文档不再推送企微。
            results.append(
                DeliveryResult(
                    key="report",
                    status="not_ready",
                    reason="report_notification_disabled",
                )
            )
        return {
            "workflow": "worklog",
            "target_date": target_date.isoformat(),
            "messages": [item.model_dump(mode="json") for item in results],
        }

    def _notify_evaluators(
        self,
        snapshot: DailySnapshot,
        context: DeliveryContext,
    ) -> list[DeliveryResult]:
        people = snapshot.organization.person_map()
        scopes = evaluator_scopes(snapshot)
        # 收件人按「名下有没有应交成员」定，不按当天有没有人交：一个没交的部长、骨干
        # 更要看到盘面去催。已交的日志只用来填「待评价」那一段。
        members = evaluator_members(snapshot)
        reports: dict[str, dict[str, list]] = {evaluator_id: {} for evaluator_id in members}
        for evaluator_id, items in members.items():
            for item in items.values():
                # 骨干由部长评，走部长版；基层由骨干评，走骨干版。
                channel = "minister" if item.role == ROLE_BACKBONE else "backbone"
                reports[evaluator_id][channel] = []
        for unit in pending_review_units(snapshot):
            table_name = evaluation_table_for(unit, snapshot.organization)
            channel = "minister" if table_name == "human_evaluations" else "backbone"
            reports.setdefault(unit.evaluator_id, {}).setdefault(channel, []).append(unit)
        results: list[DeliveryResult] = []
        for evaluator_id, channels in sorted(reports.items()):
            evaluator = people[evaluator_id]
            expected, missing = scopes.get(evaluator_id, ([], []))
            missing_names = [name.split("·")[-1] for name in missing]
            for channel in ("minister", "backbone"):
                if channel not in channels:
                    continue
                units = channels[channel]
                key = f"{snapshot.target_date}:REVIEW:{evaluator_id}:{channel}"
                # 版式按用户 2026-12-07 的样例：统计只留「应交｜实交」，
                # 未提交人员（含名单）排在待评价前面；部长版和骨干版同构。
                if channel == "minister":
                    # 部长看整个部门的提交盘面；未交按分管骨干分组列出。
                    department_id = _minister_department(units, members.get(evaluator_id, {}))
                    expected_ids, missing_ids = _department_submission(snapshot, department_id)
                    backbone_groups: dict[str, list[str]] = defaultdict(list)
                    unassigned: list[str] = []
                    for pid in missing_ids:
                        person = people[pid]
                        membership = next(
                            (m for m in person.membership_list() if m.department_id == department_id),
                            None,
                        )
                        leader = membership.leader_id if membership else None
                        if leader:
                            backbone_groups[leader].append(pid)
                        else:
                            unassigned.append(pid)
                    submitted_count = len(expected_ids) - len(missing_ids)
                    lines = [
                        f"📋 部门日志日报｜{date_cn(snapshot.target_date)}",
                        f"{greeting(evaluator)}以下为昨日部门日志提交情况。",
                        f"应交 {len(expected_ids)} 人｜实交 {submitted_count} 人",
                        f"【未提交人员 · {len(missing_ids)}人】",
                    ]
                    for leader_id in sorted(backbone_groups):
                        junior_names = "、".join(
                            people[pid].name for pid in backbone_groups[leader_id]
                        )
                        lines.append(
                            f"{people[leader_id].name}组（{len(backbone_groups[leader_id])}人）：{junior_names}"
                        )
                    if unassigned:
                        lines.append(
                            f"未分配骨干（{len(unassigned)}人）："
                            + "、".join(people[pid].name for pid in unassigned)
                        )
                    pending_reviewers = sorted(people[u.person_id].name for u in units)
                    lines += [
                        f"【待评价骨干 · {len(units)}人】",
                        *(pending_reviewers or ["暂无"]),
                    ]
                else:
                    # 骨干只看自己名下基层的情况。
                    expected_ids = expected
                    missing_ids = missing_names
                    submitted_ids = [name for name in expected if name.split("·")[-1] not in missing_ids]
                    submitted_count = len(submitted_ids)
                    pending_logs = sorted(submitted_ids)
                    lines = [
                        f"📋 小组日志日报｜{date_cn(snapshot.target_date)}",
                        f"{greeting(evaluator)}以下为昨日小组日志提交情况。",
                        f"应交 {len(expected_ids)} 人｜实交 {submitted_count} 人",
                        f"【未提交人员 · {len(missing_ids)}人】",
                    ]
                    if missing_ids:
                        lines.append("、".join(missing_ids))
                    lines += [
                        "【待评价日志】",
                        *(pending_logs or ["暂无"]),
                    ]
                if channel == "minister":
                    lines.append("请完成日志评价，并督促未交人员。")
                else:
                    lines.append("请督促上述同学提交日志。")
                if self.web_base_url:
                    lines.append(f"评价入口：{self.web_base_url}")
                message = "\n".join(lines)
                results.append(
                    self._send(
                        snapshot,
                        key,
                        evaluator,
                        message,
                        "review",
                        context,
                    )
                )
        results.extend(self._notify_team_leader(snapshot, context, notified=set(reports)))
        return results

    def _notify_team_leader(
        self,
        snapshot: DailySnapshot,
        context: DeliveryContext,
        *,
        notified: set[str],
    ) -> list[DeliveryResult]:
        """团队负责人收两条消息：各部门的未交盘面、还没完成评价的部长。

        负责人是唯一能看到全局的人；她自己名下没有应交成员，部长日报不会发给她。
        """
        organization = snapshot.organization
        leader_id = organization.team_leader_id
        if not leader_id or leader_id in notified:
            return []
        leader = organization.person_map().get(leader_id)
        if leader is None:
            return []
        people = organization.person_map()
        rows: list[str] = []
        total_expected = total_submitted = 0
        for department in sorted(organization.departments, key=lambda item: item.department_id):
            if not department.active or not department.minister_id:
                continue
            expected_ids, missing_ids = _department_submission(snapshot, department.department_id)
            submitted = len(expected_ids) - len(missing_ids)
            total_expected += len(expected_ids)
            total_submitted += submitted
            if missing_ids:
                # 没有未交人员的部门不列。
                rows.append(f"{department.name}：{len(missing_ids)} 人")
        pending: dict[str, list[str]] = defaultdict(list)
        for unit in pending_review_units(snapshot):
            pending[unit.evaluator_id].append(people[unit.person_id].name)
        rate = _submission_rate(total_submitted, total_expected)
        lines = [
            f"📋 全员日志日报｜{date_cn(snapshot.target_date)}",
            f"{greeting(leader)}以下为昨日全员日志提交情况。",
            f"应交 {total_expected} 人｜实交 {total_submitted} 人",
            f"未交 {total_expected - total_submitted} 人｜提交率 {rate}",
            "【各部门未交人数】",
            *rows,
        ]
        if self.web_base_url:
            lines.append(f"评价入口：{self.web_base_url}")
        results = [
            self._send(
                snapshot,
                f"{snapshot.target_date}:DAILY_REPORT:{leader_id}",
                leader,
                "\n".join(lines),
                "review",
                context,
            )
        ]
        # 评价待办单独一条：负责人要知道该催哪位部长。
        pending_ministers = [
            people[evaluator_id].name
            for evaluator_id in sorted(pending)
            if people[evaluator_id].membership_list()
        ]
        if pending_ministers:
            results.append(
                self._send(
                    snapshot,
                    f"{snapshot.target_date}:EVAL_PENDING:{leader_id}",
                    leader,
                    f"⚠️ 日志评价待办｜{date_cn(snapshot.target_date)}\n"
                    f"{greeting(leader)}以下部长未完成今日日志评价：{'、'.join(pending_ministers)}",
                    "review",
                    context,
                )
            )
        return results

    def _notify_documents(
        self,
        snapshot: DailySnapshot,
        objects: dict[str, CloudObject],
        context: DeliveryContext,
    ) -> list[DeliveryResult]:
        people = snapshot.organization.person_map()
        results: list[DeliveryResult] = []
        for department in snapshot.organization.departments:
            key = f"{snapshot.target_date}:DEPARTMENT:{department.department_id}"
            if key not in objects or not department.minister_id:
                continue
            minister = people[department.minister_id]
            department_name = department.name.removesuffix("部门")
            results.append(
                self._send(
                    snapshot,
                    f"{snapshot.target_date}:DOC:{key}",
                    minister,
                    f"{greeting(minister)}{date_cn(snapshot.target_date)} 的"
                    f"{department_name}部门日志已生成：{objects[key].url}",
                    "report",
                    context,
                )
            )
        team_key = f"{snapshot.target_date}:TEAM"
        if team_key in objects:
            leader_id = snapshot.organization.team_leader_id
            if not leader_id:
                raise ValueError("团队负责人缺失")
            leader = people[leader_id]
            results.append(
                self._send(
                    snapshot,
                    f"{snapshot.target_date}:DOC:{team_key}",
                    leader,
                    f"{greeting(leader)}{date_cn(snapshot.target_date)} 的团队日志已生成："
                    f"{objects[team_key].url}",
                    "report",
                    context,
                )
            )
        return results

    def _send(
        self,
        snapshot: DailySnapshot,
        key: str,
        recipient,
        message: str,
        message_type: Literal["review", "report", "alert"],
        context: DeliveryContext,
    ) -> DeliveryResult:
        target = recipient.notify_target() if recipient is not None else None
        if target is None:
            self._record_issue(
                snapshot.target_date,
                f"notification:{key}:missing-wecom-userid",
                f"通知 {key} 缺少企业微信成员账号",
            )
            return DeliveryResult(key=key, status="failed", reason="missing_wecom_userid")
        account, userid = target
        run = self.state.load_run(snapshot.target_date)
        return self.notifications.send(
            NotificationRequest(
                key=key,
                target_date=snapshot.target_date,
                created_at=run.started_at if run else snapshot.created_at,
                send_date=snapshot.target_date + timedelta(days=1),
                receive_account=account,
                receive_id=userid,
                message=message,
                workflow="worklog",
                message_type=message_type,
            ),
            context,
        )

    def retry_failed_evaluations(self, target_date: date) -> list[str]:
        snapshot = self.state.load_snapshot(target_date)
        if snapshot is None:
            return []
        due = {
            state.log_id
            for state in snapshot.ai_evaluations.values()
            if state.status == UnitStatus.FAILED
            and state.retry_after
            and state.retry_after <= self.clock.now()
        }
        for log_id in due:
            state = snapshot.ai_evaluations[log_id]
            state.status = UnitStatus.PENDING
            state.error = None
            state.retry_after = None
        self.state.save_snapshot(snapshot)
        return sorted(due)


def _minister_department(
    units: list[LogEvaluationState],
    members: dict[tuple[str, str], Membership],
) -> str:
    """部长版看一个部门的盘面：有已交日志就取日志所在部门，没人交就取名下有骨干的第一个部门。"""
    if units:
        return (units[0].department_ids or [""])[0]
    departments = sorted(
        department_id
        for (_person_id, department_id), item in members.items()
        if item.role == ROLE_BACKBONE
    )
    return departments[0]


def _department_submission(
    snapshot: DailySnapshot,
    department_id: str,
) -> tuple[list[str], list[str]]:
    """部门盘面的应交与未交名单：应交是在该部门担任基层或骨干的在编成员。"""
    organization = snapshot.organization
    expected_ids = [
        person.person_id
        for person, _membership in organization.members_in_department(department_id)
        if department_id in submittable_departments(person, organization)
    ]
    missing_ids = []
    for person_id in expected_ids:
        status = snapshot.submission_status.get(person_id)
        if status is None or department_id not in status.department_ids:
            missing_ids.append(person_id)
    return expected_ids, missing_ids


def _submission_rate(submitted: int, expected: int) -> str:
    """提交率：整数百分比不带小数，如「25%」「2.6%」。"""
    if not expected:
        return "0%"
    return f"{submitted / expected * 100:.1f}".rstrip("0").rstrip(".") + "%"
