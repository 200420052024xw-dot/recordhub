from __future__ import annotations

from recordhub.internal.periodic_analysis.models import CycleRun, DepartmentResult


NAMES = {
    "S04": "阶段工作进展",
    "S05": "人员建议",
    "S06": "idea清单",
    "S07": "重点谈话",
    "S08": "公共技术",
    "S09": "公共培训",
}

FIELD_LABELS = {
    "work_item": "工作事项",
    "current_progress": "当前进展",
    "main_difficulties": "主要困难",
    "name": "姓名",
    "result": "建议类型",
    "reason": "理由",
    "idea": "想法",
    "focus": "关注类别",
    "type": "类别",
    "problem": "解决的问题",
    "contributors": "贡献人员",
    "achievements": "已有成果",
    "usage": "适用场景",
    "suggestion": "建议",
    "todo": "待完善事项",
    "topic": "培训主题",
    "audience": "面向人员",
    "needs": "共同需求",
    "goals": "预期效果",
    "resources": "可用资源",
    "method": "开展方式",
}
NAME_FIELDS = {"participant_names", "proposers", "contributors"}


def subject(item: dict[str, object], code: str) -> str:
    if code == "S05":
        return f"{item.get('name', '')}｜{item.get('result', '')}"
    if code == "S06":
        idea = str(item.get("idea", "")).strip().split("\n")[0].strip()
        return idea[:40] or "idea"
    for key in ("work_item", "topic", "name"):
        if item.get(key):
            return str(item[key])
    return NAMES[code]


def subject_fields(code: str) -> set[str]:
    if code == "S05":
        return {"name", "result"}
    if code == "S09":
        return {"topic"}
    if code in {"S08", "S10"}:
        return {"name"}
    if code == "S04":
        return {"work_item"}
    return set()


def names_of(item: dict[str, object]) -> list[str]:
    names: list[str] = []
    for key in ("participant_names", "proposers", "contributors"):
        for name in item.get(key) or []:
            if name not in names:
                names.append(str(name))
    return names


def item_text(item: dict[str, object], code: str) -> str:
    lines = [f"-结果类别：{NAMES[code]}", f"-主题或对象：{subject(item, code)}"]
    skip = NAME_FIELDS | subject_fields(code)
    for key, value in item.items():
        if key in skip or value in ("", [], None):
            continue
        rendered = "、".join(map(str, value)) if isinstance(value, list) else str(value)
        lines.append(f"-{FIELD_LABELS.get(key, key)}：{rendered}")
    names = names_of(item)
    if names:
        lines.append(f"-涉及人员：{'、'.join(names)}")
    return "\n".join(lines)


def result_text(result: dict[str, object], code: str) -> str:
    content = result.get("content") or {}
    items = content.get("items") or []
    return "\n\n".join(item_text(item, code) for item in items) or (
        "本范围内暂无可确认的分析条目。"
    )


def department_report(run: CycleRun, draft: DepartmentResult, code: str) -> str:
    notice = run.issues.get(f"materials:{draft.department_id}", "")
    return f"{notice}\n\n{result_text(draft.drafts.get(code, {}), code)}".strip()


def team_report(run: CycleRun, code: str) -> str:
    return result_text(run.team_results.get(code, {}), code)
