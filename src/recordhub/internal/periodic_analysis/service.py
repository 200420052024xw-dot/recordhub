from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import NAMESPACE_URL, uuid5

from recordhub.internal.kernel import SHANGHAI, Clock
from recordhub.internal.notification import (
    DeliveryContext,
    DeliveryMode,
    DeliveryResult,
    NotificationRequest,
    NotificationSender,
)
from recordhub.internal.organization import Organization, OrganizationDirectory


def _date_cn(value: date) -> str:
    return f"{value.month}月{value.day}日"
from recordhub.internal.periodic_analysis.materials import MaterialPreparer
from recordhub.internal.periodic_analysis.models import (
    CycleRun,
    DepartmentAnalysis,
    DepartmentResult,
    WeeklySummaryInput,
)
from recordhub.internal.periodic_analysis.periods import material_window
from recordhub.internal.periodic_analysis.policy import PeriodicAnalysisPolicy
from recordhub.internal.periodic_analysis.ports import (
    AnalysisDocumentPublisher,
    AnalysisResultStore,
    PeriodicAnalysisStateStore,
)
from recordhub.internal.periodic_analysis.reporting import (
    NAMES,
    department_report,
    result_text,
    team_report,
)
from recordhub.internal.periodic_analysis.skills import (
    SkillRunner,
    TechnologyOutput,
    TrainingOutput,
)
from recordhub.internal.prompt import PromptProvider, StructuredGenerator


CODES = {
    "stage": ("S04",),
    "monthly": ("S05", "S06", "S07"),
    "weekly": ("S08", "S09"),
}
SUMMARY_MODELS = {"S08": TechnologyOutput, "S09": TrainingOutput}


class PeriodicAnalysisService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        state: PeriodicAnalysisStateStore,
        preparer: MaterialPreparer,
        runner: SkillRunner,
        prompts: PromptProvider,
        generator: StructuredGenerator,
        results: AnalysisResultStore,
        documents: AnalysisDocumentPublisher | None,
        notifications: NotificationSender,
        policy: PeriodicAnalysisPolicy,
        web_base_url: str = "",
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.state = state
        self.preparer = preparer
        self.runner = runner
        self.prompts = prompts
        self.generator = generator
        self.results = results
        self.documents = documents
        self.notifications = notifications
        self.policy = policy
        self.web_base_url = web_base_url.rstrip("/")

    def start(self, kind: str, scheduled_date: date) -> CycleRun:
        schedule = self._schedule(kind)
        start, end = material_window(schedule, scheduled_date)
        if end >= self.clock.now().astimezone(SHANGHAI).date():
            raise ValueError("只能分析已经结束的完整自然日")
        run_id = str(
            uuid5(NAMESPACE_URL, f"recordhub-periodic-analysis:{kind}:{scheduled_date}")
        )
        run = self.state.load(run_id)
        if run is None:
            now = self.clock.now()
            run = CycleRun(
                run_id=run_id,
                kind=kind,
                scheduled_date=scheduled_date,
                start_date=start,
                end_date=end,
                created_at=now,
                updated_at=now,
            )
            self.state.save(run)
        return self._advance(run)

    def resume(self, run_id: str) -> CycleRun:
        run = self.state.load(run_id)
        if run is None:
            raise ValueError("周期分析任务不存在")
        return self._advance(run)

    def retry_blocked(self, kind: str = "all") -> list[CycleRun]:
        runs = [
            run
            for run in self.state.all_runs()
            if run.status in {"BLOCKED", "FAILED"}
            and (kind == "all" or run.kind == kind)
        ]
        for run in runs:
            run.retry_after = None
            self.state.save(run)
            self._advance(run)
        return runs

    def _schedule(self, kind: str):
        schedule = self.policy.schedules.get(kind)
        if schedule is None:
            raise ValueError("未知的周期分析类型")
        return schedule

    def _advance(self, run: CycleRun) -> CycleRun:
        if run.status == "COMPLETED":
            return run
        now = self.clock.now()
        if run.status in {"BLOCKED", "FAILED"}:
            if run.retry_count > self.policy.retry_limit:
                return run
            if run.retry_after is not None and run.retry_after > now:
                return run
        try:
            if run.kind != "weekly" and run.review_deadline_at is None:
                run.review_deadline_at = self._cutoff(run)
            self.results.require(run.kind)
            organization = self.organization.get()
            if organization.anomalies:
                raise ValueError("组织关系异常：" + "；".join(organization.anomalies))
            if run.kind == "weekly":
                self._weekly(run, organization)
            elif now >= self._cutoff(run):
                self._freeze(run, organization)
            else:
                self._departments(run, organization)
                run.status = "WAITING_CONFIRMATION"
                self.state.save(run)
                return run
            if self.documents is not None:
                self._documents(run)
            run.status = "COMPLETED"
            run.last_error = None
            run.completed_at = self.clock.now()
            self.state.save(run)
        except ValueError as exc:
            run.status = "BLOCKED"
            run.last_error = str(exc)
            self._schedule_retry(run)
            self.state.save(run)
        except Exception as exc:
            run.status = "FAILED"
            run.last_error = f"{type(exc).__name__}: {exc}"
            self._schedule_retry(run)
            self.state.save(run)
        return run

    def _schedule_retry(self, run: CycleRun) -> None:
        run.retry_count += 1
        if run.retry_count <= self.policy.retry_limit:
            run.retry_after = self.clock.now() + timedelta(
                minutes=self.policy.retry_interval_minutes
            )
        else:
            run.retry_after = None

    def finalize_due(self) -> None:
        now = self.clock.now()
        for run in self.state.pending():
            if run.kind != "weekly" and now >= self._cutoff(run):
                self.resume(run.run_id)

    def _cutoff(self, run: CycleRun) -> datetime:
        if run.review_deadline_at is not None:
            return run.review_deadline_at
        options = self._schedule(run.kind).options
        days = int(options.get("confirmation_days", 1))
        value = str(options.get("confirmation_time", self.policy.confirmation_time))
        hour, minute = (int(part) for part in value.split(":", 1))
        return datetime.combine(
            run.scheduled_date + timedelta(days=days),
            time(hour, minute),
            SHANGHAI,
        )

    def _departments(self, run: CycleRun, organization: Organization) -> None:
        people = organization.person_map()
        departments = [
            item
            for item in organization.departments
            if item.active and item.minister_id
        ]
        if not departments:
            raise ValueError("没有有效的部门及部长")
        for department in sorted(departments, key=lambda item: item.department_id):
            minister = people[department.minister_id]
            if not minister.active:
                raise ValueError(f"部门 {department.department_id} 的部长已停用")
            draft = run.departments.setdefault(
                department.department_id,
                DepartmentResult(
                    department_id=department.department_id,
                    minister_id=minister.person_id,
                ),
            )
            if set(CODES[run.kind]) <= set(draft.final_text):
                continue
            groups = self._analysis_groups(run.kind, department, organization)
            materials = [
                self.preparer.prepare(
                    run_id=run.run_id,
                    start=run.start_date,
                    end=run.end_date,
                    department_ids=[department.department_id],
                    person_ids=group,
                    allow_partial=True,
                    with_evaluations=run.kind != "stage",
                )
                for group in groups
            ]
            for material in materials:
                if not material.input.scope.complete:
                    raise ValueError("；".join(material.input.scope.missing_sources))
            omitted = {
                source
                for material in materials
                for source in material.input.scope.omitted_sources
            }
            notice = self._partial_notice(omitted)
            if notice:
                run.issues[f"materials:{department.department_id}"] = notice.strip()
            for code in CODES[run.kind]:
                if code in draft.drafts:
                    continue
                try:
                    if run.kind == "stage":
                        result = self.runner.run(
                            code,
                            materials[0].input,
                            user_id=minister.person_id,
                        )
                        draft.drafts[code] = result.model_dump(mode="json")
                    else:
                        items: list[dict[str, object]] = []
                        for material in materials:
                            result = self.runner.run(
                                code,
                                material.input,
                                user_id=minister.person_id,
                            )
                            dump = result.model_dump(mode="json")
                            items.extend(
                                (dump.get("content") or {}).get("items", [])
                            )
                        draft.drafts[code] = {"content": {"items": items}}
                    draft.draft_text[code] = notice + result_text(
                        draft.drafts[code],
                        code,
                    )
                except Exception as exc:
                    reason = f"{type(exc).__name__}: {exc}"
                    run.issues[f"skill:{department.department_id}:{code}"] = reason
                    draft.draft_text[code] = (
                        f"生成错误：{NAMES[code]} 重试后仍未生成；{reason[:300]}"
                    )
                self.state.save(run)
            self.results.publish_department(
                run,
                department.department_id,
                {code: draft.draft_text.get(code, "") for code in CODES[run.kind]},
            )
            draft.analysis_published = True
            self.state.save(run)
            self._apply_confirmation(run, draft)

    @staticmethod
    def _analysis_groups(
        kind: str,
        department,
        organization: Organization,
    ) -> list[list[str] | None]:
        if kind == "stage":
            return [None]
        members = organization.members_in_department(
            department.department_id,
            roles={"基层学生", "骨干学生"},
        )
        groups: list[list[str]] = []
        assigned: set[str] = set()
        for core, membership in members:
            if membership.role != "骨干学生":
                continue
            group = [core.person_id]
            group.extend(
                person.person_id
                for person, other in members
                if other.role == "基层学生"
                and other.leader_id == core.person_id
            )
            assigned.update(group)
            groups.append(group)
        trailing = [
            person.person_id
            for person, membership in members
            if membership.role == "基层学生" and person.person_id not in assigned
        ]
        if trailing:
            groups.append(trailing)
        return groups or [None]

    def _apply_confirmation(self, run: CycleRun, draft: DepartmentResult) -> None:
        record = self.results.confirmation(run, draft.department_id)
        late = self.clock.now().astimezone(SHANGHAI) >= self._cutoff(run)
        if record is not None and record.submitted_at is not None:
            late = record.submitted_at.astimezone(SHANGHAI) >= self._cutoff(run)
        if record is not None and not late:
            draft.confirmation_record_id = record.record_id
            for code in CODES[run.kind]:
                decision = record.decisions.get(code, "")
                if decision == "确认无误":
                    draft.final_text[code] = draft.draft_text.get(code) or (
                        "生成错误：AI 内容缺失"
                    )
                elif decision == "需修改":
                    edited = record.edited.get(code, "").strip()
                    if not edited:
                        raise ValueError(f"{code} 选择需修改但未填写修改内容")
                    draft.final_text[code] = edited
                elif decision:
                    raise ValueError(f"{code} 确认选项无效：{decision}")
        if late:
            for code in CODES[run.kind]:
                draft.final_text.setdefault(
                    code,
                    draft.draft_text.get(code)
                    or f"生成错误：{NAMES[code]} 在截止前未生成",
                )
                if code not in draft.unconfirmed:
                    draft.unconfirmed.append(code)
        self.state.save(run)

    def _freeze(self, run: CycleRun, organization: Organization) -> None:
        if run.frozen_at is not None:
            return
        for department in organization.departments:
            if not department.active or not department.minister_id:
                continue
            draft = run.departments.setdefault(
                department.department_id,
                DepartmentResult(
                    department_id=department.department_id,
                    minister_id=department.minister_id,
                ),
            )
            try:
                self._apply_confirmation(run, draft)
            except Exception as exc:
                run.issues[f"confirmation:{department.department_id}"] = str(exc)
            for code in CODES[run.kind]:
                draft.final_text.setdefault(
                    code,
                    draft.draft_text.get(code)
                    or f"生成错误：{NAMES[code]} 在截止前未生成",
                )
        run.frozen_at = self.clock.now()
        self.state.save(run)

    def _weekly(self, run: CycleRun, organization: Organization) -> None:
        leader_id = organization.team_leader_id
        if not leader_id:
            raise ValueError("团队负责人缺失")
        people = organization.person_map()
        departments = [
            item
            for item in organization.departments
            if item.active and item.minister_id
        ]
        department_ids = sorted(item.department_id for item in departments)
        team_material = self.preparer.prepare(
            run_id=run.run_id,
            start=run.start_date,
            end=run.end_date,
            department_ids=department_ids,
            allow_partial=True,
        )
        if not team_material.input.scope.complete:
            raise ValueError("；".join(team_material.input.scope.missing_sources))
        notice = self._partial_notice(set(team_material.input.scope.omitted_sources))
        if notice:
            run.issues["materials:weekly"] = notice.strip()
        for code in CODES["weekly"]:
            if code not in run.weekly_reference:
                result = self.runner.run(code, team_material.input, user_id=leader_id)
                run.weekly_reference[code] = result.model_dump(mode="json")
                self.state.save(run)
        for department_id in department_ids:
            bucket = run.department_results.setdefault(department_id, {})
            if set(CODES["weekly"]) <= set(bucket):
                continue
            material = self.preparer.prepare(
                run_id=run.run_id,
                start=run.start_date,
                end=run.end_date,
                department_ids=[department_id],
                allow_partial=True,
            )
            if not material.input.scope.complete:
                raise ValueError("；".join(material.input.scope.missing_sources))
            minister = people[organization.department_map()[department_id].minister_id]
            for code in CODES["weekly"]:
                if code not in bucket:
                    result = self.runner.run(
                        code,
                        material.input,
                        user_id=minister.person_id,
                    )
                    bucket[code] = result.model_dump(mode="json")
                    self.state.save(run)
        names = organization.department_map()
        for code in CODES["weekly"]:
            if code in run.team_results:
                continue
            sections = [
                DepartmentAnalysis(
                    department_name=names[department_id].name,
                    items=(
                        (run.department_results[department_id].get(code) or {})
                        .get("content")
                        or {}
                    ).get("items", []),
                )
                for department_id in department_ids
            ]
            reference_items = (
                (run.weekly_reference.get(code) or {}).get("content") or {}
            ).get("items", [])
            data = WeeklySummaryInput(
                skill_code=code,
                start_date=run.start_date,
                end_date=run.end_date,
                reference_items=reference_items,
                departments=sections,
            )
            allowed_names = {
                str(name)
                for section in [reference_items, *(item.items for item in sections)]
                for item in section
                for key in ("contributors", "proposers")
                for name in (item.get(key) or [])
            }

            def validate(output, *, allowed=allowed_names) -> None:
                for item in output.items:
                    values = getattr(item, "contributors", None)
                    if values is not None and not set(values) <= allowed:
                        raise ValueError("总结的 contributors 超出本次输入人员")

            output = self.generator.execute(
                prompt_code=f"{code}10",
                template=self.prompts.builtin("S10").strip(),
                input_data=data,
                output_model=SUMMARY_MODELS[code],
                semantic_validator=validate,
                array_root=True,
            )
            content = output.model_dump(mode="json")
            for item in content.get("items", []):
                for key in ("contributors", "proposers"):
                    if isinstance(item.get(key), list):
                        item[key] = list(dict.fromkeys(item[key]))
            run.team_results[code] = {"content": content}
            self.results.publish_team(run, code, content)
            self.state.save(run)

    def _documents(self, run: CycleRun) -> None:
        if self.documents is None:
            return
        for code in CODES[run.kind]:
            if run.kind == "weekly":
                markdown = team_report(run, code)
            else:
                markdown = "\n\n".join(
                    f"## {department_id}\n{department_report(run, draft, code)}"
                    for department_id, draft in sorted(run.departments.items())
                )
            title = f"{run.scheduled_date:%m-%d} {NAMES[code]}"
            url = self.documents.publish(run, code, title, markdown)
            run.document_tokens[code] = url.rsplit("/", 1)[-1]
            run.document_urls[code] = url
            self.results.publish_report(run, code, title, url)
            self.state.save(run)

    def send_notifications(
        self,
        scheduled_date: date,
        message_type: str = "all",
        kind: str = "all",
        *,
        context: DeliveryContext | None = None,
    ) -> dict[str, object]:
        runs = [
            run
            for run in self.state.all_runs()
            if run.scheduled_date == scheduled_date
            and (kind == "all" or run.kind == kind)
        ]
        if not runs:
            raise LookupError(f"{scheduled_date} 没有匹配的周期任务")
        context = context or DeliveryContext(
            mode=DeliveryMode.MANUAL,
            target_date=scheduled_date,
        )
        organization = self.organization.get()
        people = organization.person_map()
        results: list[DeliveryResult] = []
        for run in runs:
            if message_type in {"all", "review"} and run.kind != "weekly":
                if not run.departments and run.status != "COMPLETED":
                    results.append(DeliveryResult(key=run.run_id, status="not_ready", reason="analysis_not_published"))
                for draft in run.departments.values():
                    minister = people.get(draft.minister_id)
                    if not draft.analysis_published:
                        results.append(
                            DeliveryResult(
                                key=f"{run.run_id}:{draft.department_id}",
                                status="not_ready",
                                reason="analysis_not_published",
                            )
                        )
                    elif minister is None or minister.notify_target() is None:
                        results.append(
                            DeliveryResult(
                                key=f"{run.run_id}:{draft.department_id}",
                                status="failed",
                                reason="missing_wecom_userid",
                            )
                        )
                    else:
                        results.append(
                            self._notify(
                                run,
                                f"minister:{draft.department_id}",
                                minister,
                                f"【{_date_cn(run.start_date)} 至 {_date_cn(run.end_date)} 阶段工作总结待确认】\n"
                                "请核对本部门阶段工作总结并在网页确认。"
                                + (f"\n确认入口：{self.web_base_url}" if self.web_base_url else ""),
                                "review",
                                context,
                            )
                        )
            if message_type in {"all", "report"}:
                leader = people.get(organization.team_leader_id or "")
                if not set(CODES[run.kind]) <= set(run.document_urls):
                    results.append(
                        DeliveryResult(
                            key=f"{run.run_id}:leader",
                            status="not_ready",
                            reason="documents_not_ready",
                        )
                    )
                elif leader is None or leader.notify_target() is None:
                    results.append(
                        DeliveryResult(
                            key=f"{run.run_id}:leader",
                            status="failed",
                            reason="missing_wecom_userid",
                        )
                    )
                else:
                    results.append(
                        self._notify(
                            run,
                            "leader",
                            leader,
                            "【周期分析报告已生成】\n"
                            + "\n".join(
                                f"{NAMES[code]}：{run.document_urls[code]}"
                                for code in CODES[run.kind]
                            ),
                            "report",
                            context,
                        )
                    )
        return {
            "workflow": "periodic_analysis",
            "target_date": scheduled_date.isoformat(),
            "messages": [item.model_dump(mode="json") for item in results],
        }

    def handle_confirmation(self, record_id: str) -> dict[str, object]:
        updated: list[str] = []
        organization = self.organization.get()
        for run in self.state.pending():
            if run.kind not in {"stage", "monthly"} or run.frozen_at:
                continue
            if self.clock.now().astimezone(SHANGHAI) >= self._cutoff(run):
                continue
            for draft in run.departments.values():
                self._apply_confirmation(run, draft)
            updated.append(run.run_id)
        return {"record_id": record_id, "checked_runs": updated}

    def _notify(
        self,
        run: CycleRun,
        key: str,
        recipient,
        message: str,
        message_type: str,
        context: DeliveryContext,
    ) -> DeliveryResult:
        account, userid = recipient.notify_target()
        return self.notifications.send(
            NotificationRequest(
                key=f"periodic:{run.run_id}:{key}",
                target_date=run.scheduled_date,
                created_at=run.created_at,
                send_date=run.scheduled_date,
                receive_account=account,
                receive_id=userid,
                message=message,
                workflow="periodic_analysis",
                message_type=message_type,
                kind=run.kind,
            ),
            context,
        )

    @staticmethod
    def _partial_notice(omitted: set[str]) -> str:
        return (
            f"【材料说明】本周期有 {len(omitted)} 项材料缺失或尚未完成；"
            "以下仅分析可用记录。\n"
            if omitted
            else ""
        )
