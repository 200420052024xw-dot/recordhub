from __future__ import annotations

import re

from recordhub.internal.worklog.models import DailySnapshot
from recordhub.internal.worklog.units import effective_text, units_for_log


AI_UNCONFIRMED_MARK = "（AI未确认）"
FAILED_TEXT = "评价生成失败"
_WHITESPACE = re.compile(r"\s+")


def _clean(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def _segment(positive: str, improvement: str, *, ai_mark: bool) -> str:
    segment = f"肯定之处：{_clean(positive)}；改进之处：{_clean(improvement)}"
    return f"{segment}{AI_UNCONFIRMED_MARK}" if ai_mark else segment


def render_final_evaluation(snapshot: DailySnapshot, log_id: str) -> str:
    units = units_for_log(snapshot, log_id)
    if not units:
        return ""
    segments: list[str] = []
    ai_used = False
    for unit in units:
        source, positive, improvement = effective_text(snapshot, unit)
        if source == "HUMAN":
            segments.append(_segment(positive, improvement, ai_mark=False))
            continue
        if ai_used:
            continue
        ai_used = True
        if source == "AI":
            segments.append(_segment(positive, improvement, ai_mark=True))
        else:
            segments.append(FAILED_TEXT)
    return "；".join(segments)
