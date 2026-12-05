from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Literal, Protocol

from recordhub.internal.kernel import SHANGHAI, Clock, StrictModel
from recordhub.internal.organization import OrganizationDirectory, Person
from recordhub.internal.periodic_analysis.models import (
    ReportConfirmation,
    ReportDraft,
)
from recordhub.internal.periodic_analysis.ports import (
    ReportConfirmationStore,
    ReportDraftStore,
)
from recordhub.internal.worklog.models import UnitStatus
from recordhub.internal.worklog.ports import WorkLogStateStore
from recordhub.internal.worklog.units import ai_for, evaluation_table_for, unit_key


KIND_LOG = "log"
KIND_MONTHLY = "monthly"
KIND_STAGE = "stage"
KINDS = (KIND_LOG, KIND_MONTHLY, KIND_STAGE)


class ReviewPolicy(StrictModel):
    closes_at: str
    # 开放时间：早于它和晚于 closes_at 一样不接收提交。
    opens_at: str = "00:00"
    page_size: int = 50


class PendingReviews(StrictModel):
    person_id: str
    kind: Literal["log", "monthly", "stage"] = "log"
    offset: int = 0
    page_size: int | None = None
    # 窗口外也返回只读列表：网页端在开放前和截止后仍要能看到待审内容。
    include_closed: bool = False


class ReviewSection(StrictModel):
    label: str
    text: str = ""
    url: str = ""


class EditedReview(StrictModel):
    positive: str | None = None
    improvement: str | None = None
    sections: list[ReviewSection] | None = None

    def normalized(self) -> dict[str, object]:
        result: dict[str, object] = {}
        positive = (self.positive or "").strip()
        improvement = (self.improvement or "").strip()
        if positive:
            result["positive"] = positive
        if improvement:
            result["improvement"] = improvement
        sections = []
        for section in self.sections or []:
            data: dict[str, object] = {"label": section.label}
            if section.text.strip():
                data["text"] = section.text.strip()
            if section.url.strip():
                data["url"] = section.url.strip()
            if len(data) > 1:
                sections.append(data)
        if sections:
            result["sections"] = sections
        return result


class SubmitReview(StrictModel):
    person_id: str
    item_id: str
    decision: Literal["accept", "edit"]
    edited: EditedReview | None = None


class HumanEvaluationWrite(StrictModel):
    channel: str
    person: Person
    evaluator: Person
    review_day: date
    positive: str
    improvement: str
    positive_confirmed: str
    improvement_confirmed: str
    received_at: datetime | None = None
    written_at: datetime


class ReviewInbox(Protocol):
    def record(
        self,
        kind: str,
        reviewer_name: str,
        *,
        reviewer_id: str,
        target_date: date,
        item_id: str,
        payload: dict[str, object],
    ) -> None: ...

    def documents(self, kind: str) -> list[dict[str, object]]: ...

    def discard(self, kind: str, reviewer_name: str) -> None: ...


class HumanEvaluationStore(Protocol):
    def upsert(self, write: HumanEvaluationWrite, *, cutoff: datetime) -> bool: ...


class DirectLogReviews(Protocol):
    def draft(self, log_id: str) -> tuple[str, str] | None: ...
    def submit(self, item_id: str, reviewer_id: str, at: datetime, edits: dict) -> str: ...
    def submitted(self, reviewer_id: str, day: date) -> dict[str, dict]: ...


class DirectReportReviews(Protocol):
    def submit(self, kind: str, item_id: str, reviewer_id: str, at: datetime, edits: dict) -> str: ...
    def submitted(self, reviewer_id: str, kind: str) -> dict[str, dict]: ...


class WorkLogReviewService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        snapshots: WorkLogStateStore,
        inbox: ReviewInbox | None,
        human_evaluations: HumanEvaluationStore | None,
        report_drafts: ReportDraftStore,
        report_confirmations: ReportConfirmationStore | None,
        policy: ReviewPolicy,
        direct_logs: DirectLogReviews | None = None,
        direct_reports: DirectReportReviews | None = None,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.snapshots = snapshots
        self.inbox = inbox
        self.human_evaluations = human_evaluations
        self.report_drafts = report_drafts
        self.report_confirmations = report_confirmations
        self.policy = policy
        self.direct_logs = direct_logs
        self.direct_reports = direct_reports

    def pending(self, request: PendingReviews) -> dict[str, object]:
        person = self._reviewer(request.person_id)
        if person is None:
            return {"code": "NOT_YOURS", "person_id": request.person_id}
        now = self.clock.now().astimezone(SHANGHAI)
        window = self.window(now)
        if window["state"] != "open" and not request.include_closed:
            return {"code": "CLOSED", **window}
        if request.kind == KIND_LOG:
            items = self._pending_logs(person, now.date())
        else:
            items = self._pending_reports(person, request.kind)
        page_size = request.page_size or self.policy.page_size
        page = items[request.offset : request.offset + page_size]
        next_offset = request.offset + page_size
        deadlines = []
        if items:
            deadlines.append(
                {
                    "kind": "log_evaluation" if request.kind == KIND_LOG else request.kind,
                    "count": len(items),
                    "deadline_at": window["deadline_at"],
                }
            )
        return {
            "code": "OK",
            "window": window,
            "deadlines": deadlines,
            "items": page,
            "next_offset": next_offset if next_offset < len(items) else None,
        }

    def window(self, now: datetime | None = None) -> dict[str, object]:
        """审核窗口的三种状态：开放前、开放中、已截止。"""
        current = now or self.clock.now().astimezone(SHANGHAI)
        opens = self._opens_on(current.date())
        deadline = self._deadline(current)
        if current < opens:
            state = "before"
        elif current < deadline:
            state = "open"
        else:
            state = "closed"
        return {
            "state": state,
            "opens_at": opens.isoformat(),
            "deadline_at": deadline.isoformat(),
        }

    def submitted(
        self,
        person_id: str,
        kind: str,
        day: date,
    ) -> dict[str, dict[str, object]]:
        """该审核人当天已经提交的内容，按 item_id 索引。

        待审列表本身不区分是否提交过；网页端靠这份记录显示「已确认」和提交时间。
        """
        if kind == KIND_LOG and self.direct_logs is not None:
            return self.direct_logs.submitted(person_id, day)
        if kind != KIND_LOG and self.direct_reports is not None:
            return self.direct_reports.submitted(person_id, kind)
        if self.inbox is None:
            return {}
        result: dict[str, dict[str, object]] = {}
        for document in self.inbox.documents(kind):
            if str(document.get("reviewer_id", "")) != person_id:
                continue
            if str(document.get("target_date", "")) != day.isoformat():
                continue
            for item_id, payload in self._items(document).items():
                if isinstance(payload, dict):
                    result[str(item_id)] = payload
        return result

    def submit(self, request: SubmitReview) -> dict[str, object]:
        person = self._reviewer(request.person_id)
        if person is None:
            return {"code": "NOT_YOURS", "person_id": request.person_id}
        now = self.clock.now().astimezone(SHANGHAI)
        window = self.window(now)
        if window["state"] != "open":
            return {"code": "CLOSED", **window}
        located = self._locate(person, request.item_id, now.date())
        if located is None:
            return {"code": "ITEM_NOT_FOUND", "item_id": request.item_id}
        kind, item = located
        edited = request.edited.normalized() if request.edited else {}
        if request.decision == "edit" and not edited:
            return {"code": "EMPTY_EDITED", "item_id": request.item_id}
        if kind == KIND_LOG and self.direct_logs is not None:
            code = self.direct_logs.submit(request.item_id, person.person_id, now, edited)
            return {"code": code, "item_id": request.item_id, "received": code == "OK"}
        if kind != KIND_LOG and self.direct_reports is not None:
            code = self.direct_reports.submit(kind, request.item_id, person.person_id, now, edited)
            return {"code": code, "item_id": request.item_id, "received": code == "OK"}
        if self.inbox is None:
            return {"code": "ITEM_NOT_FOUND", "item_id": request.item_id}
        payload = {
            "decision": request.decision,
            "edited": edited,
            "ai_snapshot": self._ai_snapshot(item),
            "received_at": now.isoformat(),
        }
        self.inbox.record(
            kind,
            person.name,
            reviewer_id=person.person_id,
            target_date=now.date(),
            item_id=request.item_id,
            payload=payload,
        )
        return {"code": "OK", "item_id": request.item_id, "received": True}

    def merge(self, review_date: date) -> dict[str, object]:
        written = 0 if self.inbox is None else self._merge_logs(review_date) + self._merge_reports(review_date)
        return {"date": review_date.isoformat(), "written": written}

    def _merge_logs(self, review_date: date) -> int:
        written = 0
        cutoff = self._cutoff_on(review_date)
        for document in self.inbox.documents(KIND_LOG):
            reviewer_id = str(document.get("reviewer_id", ""))
            reviewer = self.organization.get().person_map().get(reviewer_id)
            if reviewer is None:
                continue
            for item_id, payload in self._items(document).items():
                snapshot = self.snapshots.load_snapshot(review_date - timedelta(days=1))
                if snapshot is None:
                    continue
                log_id, separator, evaluator_id = str(item_id).rpartition(":")
                if not separator:
                    continue
                unit = snapshot.evaluation_units.get(unit_key(log_id, evaluator_id))
                if unit is None:
                    continue
                person = snapshot.organization.person_map().get(unit.person_id)
                evaluator = snapshot.organization.person_map().get(unit.evaluator_id)
                if person is None or evaluator is None:
                    continue
                edited = dict(payload.get("edited") or {})
                accept = payload.get("decision") == "accept"
                ai = ai_for(snapshot, log_id)
                positive = edited.get("positive") or (ai.positive_ai if ai else "") or ""
                improvement = edited.get("improvement") or (
                    ai.improvement_ai if ai else ""
                ) or ""
                write = HumanEvaluationWrite(
                    channel=evaluation_table_for(unit, snapshot.organization),
                    person=person,
                    evaluator=evaluator,
                    review_day=review_date,
                    positive=positive,
                    improvement=improvement,
                    positive_confirmed=(
                        "确认无误" if accept or not edited.get("positive") else "需修改"
                    ),
                    improvement_confirmed=(
                        "确认无误" if accept or not edited.get("improvement") else "需修改"
                    ),
                    received_at=self._parse_time(payload.get("received_at")),
                    written_at=self.clock.now(),
                )
                if self.human_evaluations.upsert(write, cutoff=cutoff):
                    written += 1
            self.inbox.discard(KIND_LOG, str(document.get("reviewer_name", "")))
        return written

    def _merge_reports(self, review_date: date) -> int:
        written = 0
        for kind in (KIND_STAGE, KIND_MONTHLY):
            if not self.report_confirmations.supports(kind):
                continue
            cutoff = self._cutoff_on(review_date)
            for document in self.inbox.documents(kind):
                for task_id, payload in self._items(document).items():
                    edited = dict(payload.get("edited") or {})
                    sections = edited.get("sections") or []
                    write = ReportConfirmation(
                        kind=kind,
                        task_id=str(task_id),
                        accept=payload.get("decision") == "accept",
                        edited={
                            str(section.get("label")): str(section.get("text", ""))
                            for section in sections
                        },
                        received_at=self._parse_time(payload.get("received_at")),
                    )
                    if self.report_confirmations.upsert(write, cutoff=cutoff):
                        written += 1
                self.inbox.discard(kind, str(document.get("reviewer_name", "")))
        return written

    def _reviewer(self, person_id: str) -> Person | None:
        person = self.organization.get().person_map().get(person_id)
        return person if person is not None and person.active else None

    def _pending_logs(self, person: Person, today: date) -> list[dict[str, object]]:
        snapshot = self.snapshots.load_snapshot(today - timedelta(days=1))
        if snapshot is None:
            return []
        items: list[dict[str, object]] = []
        for key, unit in sorted(snapshot.evaluation_units.items()):
            if unit.evaluator_id != person.person_id:
                continue
            if unit.status != UnitStatus.WAITING_CONFIRMATION and self.direct_logs is None:
                continue
            log = next(
                (item for item in snapshot.logs if item.log_id == unit.log_id),
                None,
            )
            if log is None:
                continue
            items.append(self._log_item(snapshot, log, unit, key))
        return items

    def _pending_reports(self, person: Person, kind: str) -> list[dict[str, object]]:
        return [
            self._draft_item(draft, kind)
            for draft in self.report_drafts.pending_drafts(kind)
            if draft.owner_id == person.person_id
        ]

    def _locate(
        self,
        person: Person,
        item_id: str,
        today: date,
    ) -> tuple[str, dict[str, object]] | None:
        for kind in KINDS:
            found = (
                self._lookup_log(item_id, today)
                if kind == KIND_LOG
                else self._lookup_report(kind, item_id)
            )
            if found is None:
                continue
            item, reviewer_id = found
            if reviewer_id != person.person_id:
                return None
            return kind, item
        return None

    def _lookup_log(
        self,
        item_id: str,
        today: date,
    ) -> tuple[dict[str, object], str] | None:
        snapshot = self.snapshots.load_snapshot(today - timedelta(days=1))
        if snapshot is None:
            return None
        log_id, separator, evaluator_id = item_id.rpartition(":")
        if not separator:
            return None
        unit = snapshot.evaluation_units.get(unit_key(log_id, evaluator_id))
        if unit is None or (unit.status != UnitStatus.WAITING_CONFIRMATION and self.direct_logs is None):
            return None
        log = next((item for item in snapshot.logs if item.log_id == log_id), None)
        if log is None:
            return None
        return self._log_item(snapshot, log, unit, item_id), unit.evaluator_id

    def _log_item(self, snapshot, log, unit, item_id: str) -> dict[str, object]:
        people = snapshot.organization.person_map()
        departments = snapshot.organization.department_map()
        ai = ai_for(snapshot, log.log_id)
        original = self.direct_logs.draft(log.log_id) if self.direct_logs is not None else None
        department = (
            departments.get(unit.department_ids[0]) if unit.department_ids else None
        )
        item = {
            "item_id": item_id,
            "kind": "log_evaluation",
            "date": snapshot.target_date.isoformat(),
            "name": people[log.person_id].name if log.person_id in people else log.person_id,
            "department_name": department.name if department else "",
            "log": {
                "progress": log.progress,
                "difficulties": log.difficulties,
                "reflection": log.reflection,
                "other": log.other,
            },
            "positive": ai.positive_ai if ai else "",
            "improvement": ai.improvement_ai if ai else "",
            "ai_status": ai.fallback if ai else "failed",
        }
        if self.direct_logs is not None:
            item["positive"], item["improvement"] = original or ("", "")
            item["ai_status"] = "" if original else "failed"
        return item

    def _lookup_report(
        self,
        kind: str,
        item_id: str,
    ) -> tuple[dict[str, object], str] | None:
        for draft in self.report_drafts.pending_drafts(kind):
            if draft.task_id == item_id:
                return self._draft_item(draft, kind), draft.owner_id
        return None

    @staticmethod
    def _draft_item(draft: ReportDraft, kind: str) -> dict[str, object]:
        return {
            "item_id": draft.task_id,
            "kind": "monthly" if kind == KIND_MONTHLY else "stage_summary",
            "date": draft.date.isoformat(),
            "name": draft.name,
            "sections": [
                {"label": section.label, "text": section.text}
                for section in draft.sections
            ],
        }

    @staticmethod
    def _ai_snapshot(item: dict[str, object]) -> dict[str, object] | None:
        if item.get("kind") == "log_evaluation":
            if item.get("ai_status") == "failed":
                return None
            return {
                "positive": item.get("positive", ""),
                "improvement": item.get("improvement", ""),
            }
        return {"sections": item.get("sections", [])}

    @staticmethod
    def _parse_time(value: object) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    @staticmethod
    def _items(document: dict[str, object]) -> dict[str, object]:
        items = document.get("items")
        return items if isinstance(items, dict) else {}

    def _cutoff_on(self, day: date) -> datetime:
        hour, minute = (int(value) for value in self.policy.closes_at.split(":", 1))
        return datetime.combine(day, time(hour, minute), SHANGHAI)

    def _opens_on(self, day: date) -> datetime:
        hour, minute = (int(value) for value in self.policy.opens_at.split(":", 1))
        return datetime.combine(day, time(hour, minute), SHANGHAI)

    def _deadline(self, now: datetime) -> datetime:
        return self._cutoff_on(now.date())
