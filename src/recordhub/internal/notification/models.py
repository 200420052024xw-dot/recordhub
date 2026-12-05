from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from recordhub.internal.kernel import StrictModel


class DeliveryMode(StrEnum):
    AUTOMATIC = "automatic"
    MANUAL = "manual"
    CAPTURE = "capture"


class DeliveryContext(StrictModel):
    mode: DeliveryMode = DeliveryMode.AUTOMATIC
    target_date: date | None = None
    confirm_unsent: bool = False


class NotificationRequest(StrictModel):
    key: str
    target_date: date
    created_at: datetime
    send_date: date
    # 企业微信主体 + 成员 userid；两个企业主体共用同一套业务数据。
    receive_account: str = "default"
    receive_id: str
    message: str
    workflow: Literal["worklog", "periodic_analysis", "system"]
    message_type: Literal["review", "report", "alert", "reminder"]
    kind: str = "all"


class DeliveryResult(StrictModel):
    key: str
    status: Literal[
        "sent",
        "suppressed",
        "already_sent",
        "not_ready",
        "failed",
    ]
    message_id: str | None = None
    reason: str | None = None
