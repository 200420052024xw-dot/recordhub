"""Platform-neutral storage ports for the review (批改) domain.

业务代码通过这些领域语义接口访问存储；``data.feishu_adapters`` 提供飞书
多维表格实现。将来更换存储（数据库等）只需提供满足同一协议的实现，
业务层不用改动。

端口只讲业务语言：写一条人工评价、写一份报告确认、取待确认的报告草稿。
飞书特有的概念（record_id、fields 列名、人员引用格式）都留在适配器里。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, runtime_checkable

from schema.domain import Person


@dataclass(frozen=True, slots=True)
class ReportSection:
    """报告草稿的一个内容板块。"""

    label: str
    text: str


@dataclass(frozen=True, slots=True)
class ReportDraft:
    """一份待部长确认的报告草稿（每部门最近一轮）。"""

    task_id: str
    date: date
    name: str          # 部门名；取不到时退回部长姓名
    owner_id: str      # 部长 person_id
    sections: tuple[ReportSection, ...]


@dataclass(frozen=True, slots=True)
class HumanEvaluationWrite:
    """一条人工评价的写回内容。

    ``channel`` 是逻辑渠道（部长审骨干 / 骨干审基层），实现自行映射到
    具体存储位置。``positive_confirmed`` / ``improvement_confirmed`` 取
    「确认无误 / 需修改」，与人工评价读取侧共用同一词表。
    """

    channel: str
    person: Person       # 被评价人
    evaluator: Person    # 评价人
    review_day: date
    positive: str
    improvement: str
    positive_confirmed: str
    improvement_confirmed: str
    received_at: datetime | None   # 对话入口收下批改的时刻；缺失为 None
    written_at: datetime           # 本次写回时刻（作为新行的评价时间）


@dataclass(frozen=True, slots=True)
class ReportConfirmationWrite:
    """一份报告确认的写回内容。

    ``edited`` 以草稿板块 label 为键，只带被修改的板块；未修改的板块
    不在其中，由实现按「确认无误」处理。
    """

    kind: str                      # "stage" / "monthly"
    task_id: str
    accept: bool                   # 是否整体确认
    edited: dict[str, str]
    received_at: datetime | None


@runtime_checkable
class ReportDraftStore(Protocol):
    """读报告草稿：每部门最近一轮、尚未确认的草稿。"""

    def pending_drafts(self, kind: str) -> list[ReportDraft]: ...


@runtime_checkable
class HumanEvaluationStore(Protocol):
    """写人工评价：按（被评价人、评价人、审核日）幂等 upsert。

    返回是否写入。截止时刻之前的既有行若比对话批改更晚，由实现保留
    既有行并返回 False。
    """

    def upsert(self, write: HumanEvaluationWrite, *, cutoff: datetime) -> bool: ...


@runtime_checkable
class ReportConfirmationStore(Protocol):
    """写报告确认：按任务编号幂等 upsert。"""

    def supports(self, kind: str) -> bool: ...

    def upsert(self, write: ReportConfirmationWrite, *, cutoff: datetime) -> bool: ...
