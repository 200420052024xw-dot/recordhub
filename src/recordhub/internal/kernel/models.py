from __future__ import annotations

from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field


JsonDict = dict[str, Any]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Issue(StrictModel):
    code: str
    message: str
    details: JsonDict = Field(default_factory=dict)


class ExecutionReport(StrictModel):
    status: str
    issues: list[Issue] = Field(default_factory=list)
    events: list[JsonDict] = Field(default_factory=list)


ItemT = TypeVar("ItemT")


class Page(StrictModel, Generic[ItemT]):
    items: list[ItemT]
    next_cursor: str | None = None


class AppointmentPlan(StrictModel):
    key: str
    action: str
    payload: dict[str, Any]
    due_at: datetime
    lane: Literal["control", "ai"] = "control"
    expires_at: datetime | None = None
