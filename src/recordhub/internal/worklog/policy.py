from __future__ import annotations

from recordhub.internal.kernel import StrictModel


class WorkLogPolicy(StrictModel):
    run_at: str = "01:00"
    material_days_ago: int = 1
    statistics_scheduled: bool = True
    # 提交统计定版快照时间（早于次日生成，锁定前一天的最终提交情况）；空串关闭。
    statistics_at: str = ""
    # 审核截止时间：既是自动定稿闸门，也是评审批改窗口的截止。
    auto_advance_at: str = ""
    # 审核截止后的定稿链（合并人工评价 → 自动定稿 → 学生反馈/督办通知）
    # 的启动时间；空串则不排程定稿链。
    finalize_chain_at: str = ""
    notify_at: str = "08:00"
    report_notify_at: str = "22:00"
    # 部长晨报（昨日提交情况 + 待审批 + 入口链接）；空串关闭。
    morning_report_at: str = ""
    # 未交日志成员提醒：常规与临截止两轮；空串关闭。
    remind_unsubmitted_at: str = ""
    remind_unsubmitted_final_at: str = ""
    # 部长审批提醒：常规与临截止两轮；空串关闭。
    minister_remind_at: str = ""
    minister_remind_final_at: str = ""
    llm_retry_interval_minutes: int = 60
    llm_retry_limit: int = 3
    batch_limit: int = 50
