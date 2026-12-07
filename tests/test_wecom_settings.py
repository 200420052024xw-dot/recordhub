from __future__ import annotations

import os
import unittest
from datetime import date
from unittest import mock

from recordhub.composition.settings import AppSettings


ENV = {
    "DEEPSEEK_API_KEY": "k",
    "DEEPSEEK_MODEL": "m",
    "RECORDHUB_MYSQL_HOST": "127.0.0.1",
    "RECORDHUB_MYSQL_USER": "u",
    "RECORDHUB_MYSQL_DATABASE": "d",
}
WECOM_ENV = {
    **ENV,
    "RECORDHUB_WECOM_DEFAULT_CORPID": "corp-default",
    "RECORDHUB_WECOM_DEFAULT_SECRET": "s1",
    "RECORDHUB_WECOM_DEFAULT_AGENTID": "100000",
    "RECORDHUB_WECOM_CORP_B_CORPID": "corp-b",
    "RECORDHUB_WECOM_CORP_B_SECRET": "s2",
    "RECORDHUB_WECOM_CORP_B_AGENTID": "100001",
    "RECORDHUB_WECOM_ADMIN_ACCOUNT": "corp-b",
    "RECORDHUB_WECOM_ADMIN_USERID": "boss",
}


class StartDateSettingsTests(unittest.TestCase):
    def test_start_date_is_parsed(self):
        with mock.patch.dict(os.environ, {**ENV, "RECORDHUB_START_DATE": "2026-12-08"}, clear=True):
            settings = AppSettings.from_env()
        self.assertEqual(date(2026, 12, 8), settings.start_date)

    def test_missing_start_date_means_data_driven(self):
        with mock.patch.dict(os.environ, dict(ENV), clear=True):
            settings = AppSettings.from_env()
        self.assertIsNone(settings.start_date)

    def test_invalid_start_date_fails_fast(self):
        with mock.patch.dict(os.environ, {**ENV, "RECORDHUB_START_DATE": "2026/12/08"}, clear=True):
            with self.assertRaises(ValueError):
                AppSettings.from_env()


class WecomSettingsTests(unittest.TestCase):
    def test_two_bot_accounts_enable_notifications_without_application_credentials(self):
        env = dict(ENV, RECORDHUB_WECOM_DEFAULT_BOT_ID="first",
                   RECORDHUB_WECOM_DEFAULT_BOT_SECRET="secret-first",
                   RECORDHUB_WECOM_CORP_B_BOT_ID="second",
                   RECORDHUB_WECOM_CORP_B_BOT_SECRET="secret-second")
        with mock.patch.dict(os.environ, env, clear=True):
            wecom = AppSettings.from_env().wecom
        self.assertTrue(wecom.configured)
        self.assertEqual({}, wecom.accounts)
        self.assertEqual({"default", "corp-b"}, set(wecom.bot_accounts))

    def test_no_wecom_env_means_disabled(self):
        with mock.patch.dict(os.environ, ENV, clear=True):
            settings = AppSettings.from_env()
        self.assertIsNone(settings.wecom)

    def test_accounts_are_parsed_from_prefixed_env_vars(self):
        with mock.patch.dict(os.environ, WECOM_ENV, clear=True):
            settings = AppSettings.from_env()
        accounts = settings.wecom.accounts
        self.assertEqual({"default", "corp-b"}, set(accounts))
        self.assertEqual("corp-default", accounts["default"].corp_id)
        self.assertEqual(100001, accounts["corp-b"].agent_id)
        self.assertEqual("corp-b", settings.wecom.admin_account)
        self.assertEqual("boss", settings.wecom.admin_userid)

    def test_incomplete_account_fails_fast(self):
        broken = dict(WECOM_ENV)
        del broken["RECORDHUB_WECOM_CORP_B_SECRET"]
        with mock.patch.dict(os.environ, broken, clear=True):
            with self.assertRaises(ValueError):
                AppSettings.from_env()

    def test_agentid_must_be_a_number(self):
        broken = dict(WECOM_ENV, RECORDHUB_WECOM_DEFAULT_AGENTID="abc")
        with mock.patch.dict(os.environ, broken, clear=True):
            with self.assertRaises(ValueError):
                AppSettings.from_env()

    def test_admin_defaults_to_the_default_account(self):
        env = {key: value for key, value in WECOM_ENV.items() if not key.startswith("RECORDHUB_WECOM_ADMIN_ACCOUNT")}
        with mock.patch.dict(os.environ, env, clear=True):
            settings = AppSettings.from_env()
        self.assertEqual("default", settings.wecom.admin_account)


if __name__ == "__main__":
    unittest.main()
