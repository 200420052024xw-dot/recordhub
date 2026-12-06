from __future__ import annotations

import re

from recordhub.internal.worklog.models import DailySnapshot
from recordhub.internal.worklog.units import effective_text, units_for_log


AI_UNCONFIRMED_MARK = "注：本条评价由 AI 生成，无上级确认"
FAILED_TEXT = "评价生成失败"
_INLINE_WHITESPACE = re.compile(r"[ \t\u3000]+")
_INLINE_POINT = re.compile(r"\s+(?=\d+[)、.]\s*)|(?<=[。！？；;])\s*(?=\d+[)、.]\s*)")
_POINT_PREFIX = re.compile(r"^\d+[)、.]\s*")


def _clean(text: str) -> str:
    """压缩行内空白、去掉空行，但保留换行——让分点各占一行。"""
    lines = (_INLINE_WHITESPACE.sub(" ", line).strip() for line in text.splitlines())
    joined = "\n".join(line for line in lines if line)
    return _INLINE_POINT.sub("\n", joined)


def _points(text: str) -> list[str]:
    """把一段评语拆成逐条观点，并剥掉模型自带的编号（编号由渲染统一排）。"""
    points = []
    for line in _clean(text).split("\n"):
        point = _POINT_PREFIX.sub("", line).strip()
        if point:
            points.append(point)
    return points


def _segment(positive: str, improvement: str, *, ai_mark: bool, start: int = 1) -> tuple[str, int]:
    """渲染「肯定之处/改进之处」一块，编号从 start 起全篇连续。"""
    lines = ["肯定之处："]
    no = start
    for point in _points(positive):
        lines.append(f"{no}. {point}")
        no += 1
    lines.append("")
    lines.append("改进之处：")
    for point in _points(improvement):
        lines.append(f"{no}. {point}")
        no += 1
    if ai_mark:
        lines.append("")
        lines.append(AI_UNCONFIRMED_MARK)
    return "\n".join(lines), no


def render_final_evaluation(snapshot: DailySnapshot, log_id: str) -> str:
    units = units_for_log(snapshot, log_id)
    if not units:
        return ""
    blocks: list[str] = []
    no = 1
    ai_used = False
    for unit in units:
        source, positive, improvement = effective_text(snapshot, unit)
        if source == "HUMAN":
            block, no = _segment(positive, improvement, ai_mark=False, start=no)
            blocks.append(block)
            continue
        if ai_used:
            continue
        ai_used = True
        if source == "AI":
            block, no = _segment(positive, improvement, ai_mark=True, start=no)
            blocks.append(block)
        else:
            blocks.append(FAILED_TEXT)
    return "\n\n".join(blocks)
