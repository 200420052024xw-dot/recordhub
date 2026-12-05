from __future__ import annotations

import unittest
from dataclasses import replace
from unittest import mock

from recordhub.composition.runtime import build_notifications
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


if __name__ == "__main__":
    unittest.main()
