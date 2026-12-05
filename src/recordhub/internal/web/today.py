"""网页端的「今日」视图：一个人今天要填什么、审什么。

只做聚合与展示口径；提交日志和提交审核仍走各自的领域服务。
"""

from __future__ import annotations

from datetime import date

from recordhub.internal.kernel import SHANGHAI, Clock
from recordhub.internal.organization import OrganizationDirectory, Person
from recordhub.internal.organization.access import member_roles
from recordhub.internal.organization.rules import ROLE_BACKBONE, ROLE_MINISTER
from recordhub.internal.worklog.models import WorkLogSubmission
from recordhub.internal.worklog.review import (
    KIND_LOG,
    KIND_MONTHLY,
    KIND_STAGE,
    PendingReviews,
    WorkLogReviewService,
)
from recordhub.internal.worklog.submission import (
    SUPPORTED_ROLES,
    WorkLogSubmissionService,
)

LABELS = {
    "review": "审核日志",
    "stage": "审核阶段小结",
    "monthly": "审核月度报告",
    "fill": "填写日志",
}
# 日志评价人只有骨干（评基层）和部长（评骨干）；报告草稿只发给部长。
EVALUATOR_ROLES = frozenset({ROLE_BACKBONE, ROLE_MINISTER})
REPORT_ROLES = frozenset({ROLE_MINISTER})
LOG_FIELDS = ("progress", "difficulties", "reflection", "other")


def _edited(record: dict[str, object]) -> dict[str, object]:
    edited = record.get("edited")
    return edited if isinstance(edited, dict) else {}


def _log_submitted(
    record: dict[str, object] | None,
    positive_ai: str,
    improvement_ai: str,
) -> dict[str, object] | None:
    """已提交的评语：改过的取改后内容，没改的取 AI 原文。"""
    if not record:
        return None
    edited = _edited(record)
    return {
        "at": str(record.get("received_at") or ""),
        "decision": str(record.get("decision") or ""),
        "positive": str(edited.get("positive") or positive_ai),
        "improvement": str(edited.get("improvement") or improvement_ai),
    }


def _report_submitted(
    record: dict[str, object] | None,
    sections: list[dict[str, str]],
) -> dict[str, object] | None:
    if not record:
        return None
    edited = _edited(record)
    edited_texts = {
        str(section.get("label", "")): str(section.get("text", ""))
        for section in (edited.get("sections") or [])
        if isinstance(section, dict)
    }
    return {
        "at": str(record.get("received_at") or ""),
        "decision": str(record.get("decision") or ""),
        "sections": [
            {
                "label": section["label"],
                "text": edited_texts.get(section["label"], section["text"]),
            }
            for section in sections
        ],
    }


class WebTodayService:
    def __init__(
        self,
        *,
        clock: Clock,
        organization: OrganizationDirectory,
        submissions: WorkLogSubmissionService,
        reviews: WorkLogReviewService,
    ) -> None:
        self.clock = clock
        self.organization = organization
        self.submissions = submissions
        self.reviews = reviews

    def today(self, person_id: str) -> dict[str, object] | None:
        """登录者今天的待办；人不在册或已停用时返回 None。"""
        person = self._person(person_id)
        if person is None:
            return None
        day = self.clock.now().astimezone(SHANGHAI).date()
        roles = member_roles(person)
        fill = self._fill(person, roles, day)
        review = self._review(person, roles, day)
        stage = self._reports(person, roles, KIND_STAGE, day)
        monthly = self._reports(person, roles, KIND_MONTHLY, day)
        sections: list[dict[str, object]] = []
        if review is not None:
            sections.append(
                {
                    "id": "review",
                    "label": LABELS["review"],
                    "count": sum(
                        1 for item in review["items"] if item["submitted"] is None
                    ),
                }
            )
        if stage["items"]:
            sections.append({"id": "stage", "label": LABELS["stage"]})
        if monthly["items"]:
            sections.append({"id": "monthly", "label": LABELS["monthly"]})
        if fill is not None:
            sections.append({"id": "fill", "label": LABELS["fill"]})
        return {
            "date": day.isoformat(),
            "person": {
                "id": person.person_id,
                "name": person.name,
                "role": person.role,
                "department": self._department_name(person),
            },
            "sections": sections,
            "fill": fill,
            "review": review,
            "stage": stage,
            "monthly": monthly,
        }

    def _person(self, person_id: str) -> Person | None:
        person = self.organization.get().person_map().get((person_id or "").strip())
        return person if person is not None and person.active else None

    def _department_name(self, person: Person) -> str:
        department = self.organization.get().department_map().get(
            person.department_id or ""
        )
        return department.name if department else ""

    def _fill(
        self,
        person: Person,
        roles: set[str],
        day: date,
    ) -> dict[str, object] | None:
        if not roles & SUPPORTED_ROLES:
            return None
        staged = [
            item
            for item in self.submissions.pending(day).values()
            if item.person_id == person.person_id
        ]
        # 「交一份」（部门为空）优先；只有分部门提交时取最近的一次。
        merged = [item for item in staged if item.department_id is None]
        if merged:
            chosen = merged[0]
        elif staged:
            chosen = max(staged, key=lambda item: item.submitted_at)
        else:
            chosen = None
        departments = self.organization.get().department_map()
        return {
            "window": self.submissions.submit_window(),
            "submission": None if chosen is None else self._submission_view(chosen),
            "departments": [
                {"id": member.department_id, "name": departments[member.department_id].name}
                for member in person.membership_list()
                if member.role in SUPPORTED_ROLES and member.department_id in departments
                and departments[member.department_id].active
            ],
            "submissions": {
                item.department_id: self._submission_view(item)
                for item in staged if item.department_id is not None
            },
        }

    @staticmethod
    def _submission_view(item: WorkLogSubmission) -> dict[str, object]:
        return {
            "progress": item.progress,
            "difficulties": item.difficulties,
            "reflection": item.reflection,
            "other": item.other,
            "submitted_at": item.submitted_at.astimezone(SHANGHAI).isoformat(),
        }

    def _review(
        self,
        person: Person,
        roles: set[str],
        day: date,
    ) -> dict[str, object] | None:
        if not roles & EVALUATOR_ROLES:
            return None
        result = self.reviews.pending(
            PendingReviews(
                person_id=person.person_id,
                kind=KIND_LOG,
                include_closed=True,
            )
        )
        window = result.get("window") or self.reviews.window()
        items = result.get("items") if result.get("code") == "OK" else []
        submitted = self.reviews.submitted(person.person_id, KIND_LOG, day)
        return {
            "window": window,
            "items": [
                self._log_item(item, submitted.get(str(item.get("item_id", ""))))
                for item in items or []
            ],
        }

    @staticmethod
    def _log_item(
        item: dict[str, object],
        record: dict[str, object] | None,
    ) -> dict[str, object]:
        log = item.get("log") if isinstance(item.get("log"), dict) else {}
        positive = str(item.get("positive") or "")
        improvement = str(item.get("improvement") or "")
        # AI 没写出来（失败或两栏都空）时按「AI 未生成」处理：两栏都要人工填。
        has_ai = item.get("ai_status") != "failed" and bool(
            positive.strip() or improvement.strip()
        )
        return {
            "id": str(item.get("item_id", "")),
            "person": str(item.get("name", "")),
            "department": str(item.get("department_name", "")),
            "date": str(item.get("date", "")),
            "log": {field: str(log.get(field) or "") for field in LOG_FIELDS},
            "ai": {"positive": positive, "improvement": improvement} if has_ai else None,
            "submitted": _log_submitted(record, positive, improvement),
        }

    def _reports(
        self,
        person: Person,
        roles: set[str],
        kind: str,
        day: date,
    ) -> dict[str, object]:
        # 非部长不查报告草稿：没必要为没有审批资格的人付这个代价。
        if not roles & REPORT_ROLES:
            return {"window": self.reviews.window(), "items": []}
        result = self.reviews.pending(
            PendingReviews(
                person_id=person.person_id,
                kind=kind,
                include_closed=True,
            )
        )
        window = result.get("window") or self.reviews.window()
        items = result.get("items") if result.get("code") == "OK" else []
        submitted = self.reviews.submitted(person.person_id, kind, day)
        return {
            "window": window,
            "items": [
                self._report_item(item, submitted.get(str(item.get("item_id", ""))))
                for item in items or []
            ],
        }

    @staticmethod
    def _report_item(
        item: dict[str, object],
        record: dict[str, object] | None,
    ) -> dict[str, object]:
        sections = [
            {
                "label": str(section.get("label", "")),
                "text": str(section.get("text", "")),
            }
            for section in (item.get("sections") or [])
            if isinstance(section, dict)
        ]
        return {
            "id": str(item.get("item_id", "")),
            "name": str(item.get("name", "")),
            "date": str(item.get("date", "")),
            "sections": sections,
            "submitted": _report_submitted(record, sections),
        }
