"""Minimal cross-domain primitives."""

from recordhub.internal.kernel.errors import DomainError
from recordhub.internal.kernel.models import (
    AppointmentPlan,
    ExecutionReport,
    Issue,
    JsonDict,
    Page,
    StrictModel,
)
from recordhub.internal.kernel.time import SHANGHAI, Clock

__all__ = [
    "Clock",
    "AppointmentPlan",
    "DomainError",
    "ExecutionReport",
    "Issue",
    "JsonDict",
    "Page",
    "SHANGHAI",
    "StrictModel",
]
