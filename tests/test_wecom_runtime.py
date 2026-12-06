from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from recordhub.composition.runtime import Application, _plan_day, build_notifications
from recordhub.composition.schedules import load_schedule_config
from recordhub.composition.settings import AppSettings, WecomAccountSettings, WecomSettings
from recordhub.external.persistence.local_workflow_services import PausedNotifications
from recordhub.external.wecom.delivery import WeComNotificationSender


def settings_with_wecom() -> AppSettings:
    base = AppSettings(deepseek=None)  # deepseek 只被 _notifications 忽略
    wecom = WecomSettings(
        accounts={"default": WecomAccountSettings("corp-x", "s", 100000)},
        admin_userid="boss",
    )
    return replace(base, wecom=wecom)


class NoNetworkTransport:
    def request(self, *args, **kwargs):
        raise AssertionError("装配阶段不应发起网络请求")


class BuildNotificationsTests(unittest.TestCase):
    def test_configured_notifications_schedule_review_without_report_delivery(self):
        schedules = load_schedule_config(Path(__file__).resolve().parents[1] / "config" / "schedules.toml")
        day = date(2026, 12, 1)
        with mock.patch("recordhub.composition.runtime.FilePeriodicAnalysisStateStore"):
            settings = replace(settings_with_wecom(), workflow2_enabled=True)
            plans = _plan_day(SimpleNamespace(settings=settings, schedules=schedules), day)
        actions = {plan.action for plan in plans}
        self.assertIn("worklog.review", actions)
        self.assertIn("periodic.review", actions)
        # 定稿链与提醒动作（企微可用时排程）
        self.assertIn("worklog.finalize_day", actions)
        self.assertIn("worklog.statistics", actions)
        self.assertIn("worklog.remind_unsubmitted", actions)
        self.assertNotIn("worklog.minister_report", actions)
        self.assertIn("worklog.minister_remind", actions)
        # 合并/关闭/反馈/督办都并入定稿链，不再单独排程
        self.assertNotIn("worklog.merge_reviews", actions)
        self.assertNotIn("worklog.close", actions)
        self.assertNotIn("worklog.student_feedback", actions)
        self.assertNotIn("worklog.accountability", actions)
        self.assertNotIn("worklog.send", actions)

    def test_scheduler_uses_automatic_delivery_and_retries_when_drafts_are_not_ready(self):
        app = SimpleNamespace(worklogs=mock.Mock())
        app.worklogs.send_notifications.return_value = {"messages": [{"status": "not_ready"}]}
        with self.assertRaisesRegex(RuntimeError, "待审"):
            Application.handle(app, "worklog.review", {"target_date": "2026-12-01"})
        self.assertEqual(app.worklogs.send_notifications.call_args.kwargs["context"].mode, "automatic")

    def test_without_wecom_settings_notifications_stay_paused(self):
        settings = AppSettings(deepseek=None)
        notifications, client = build_notifications(settings, NoNetworkTransport())
        self.assertIsInstance(notifications, PausedNotifications)
        self.assertIsNone(client)

    def test_with_wecom_settings_the_real_sender_is_built(self):
        settings = settings_with_wecom()
        notifications, client = build_notifications(settings, NoNetworkTransport())
        self.assertIsInstance(notifications, WeComNotificationSender)
        self.assertIsNotNone(client)

    def test_empty_account_table_falls_back_to_paused(self):
        settings = replace(settings_with_wecom(), wecom=WecomSettings(accounts={}))
        notifications, client = build_notifications(settings, NoNetworkTransport())
        self.assertIsInstance(notifications, PausedNotifications)
        self.assertIsNone(client)

    def test_finalize_day_chain_runs_merge_finalize_then_notifications(self):
        chain = mock.Mock()
        chain.finalize_pending_confirmations.return_value = {
            "target_date": "2026-12-04", "human_confirmed": 1, "auto_confirmed": 2,
            "final_written": 3, "errors": [],
        }
        app = SimpleNamespace(reviews=chain, worklogs=chain, reminders=chain)
        Application.handle(app, "worklog.finalize_day", {"target_date": "2026-12-04"})
        self.assertEqual(
            [
                mock.call.merge(date(2026, 12, 4)),
                mock.call.finalize_pending_confirmations(date(2026, 12, 4)),
                mock.call.student_feedback(date(2026, 12, 4)),
                mock.call.accountability(date(2026, 12, 4)),
            ],
            chain.mock_calls,
        )

    def test_finalize_day_failure_skips_notifications_and_raises(self):
        app = SimpleNamespace(
            reviews=mock.Mock(),
            worklogs=mock.Mock(),
            reminders=mock.Mock(),
        )
        app.worklogs.finalize_pending_confirmations.return_value = {
            "target_date": "2026-12-04", "status": "waiting",
        }
        with self.assertRaisesRegex(RuntimeError, "定稿链未完成"):
            Application.handle(app, "worklog.finalize_day", {"target_date": "2026-12-04"})
        app.reminders.student_feedback.assert_not_called()
        app.reminders.accountability.assert_not_called()

    def test_without_reminders_finalize_day_still_finalizes(self):
        app = SimpleNamespace(reviews=mock.Mock(), worklogs=mock.Mock(), reminders=None)
        app.worklogs.finalize_pending_confirmations.return_value = {"errors": []}
        Application.handle(app, "worklog.finalize_day", {"target_date": "2026-12-04"})
        app.worklogs.finalize_pending_confirmations.assert_called_once()


if __name__ == "__main__":
    unittest.main()
