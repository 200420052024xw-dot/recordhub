"""可观测性脱敏回归：口令与令牌既不能出现在日志里，也不能出现在字段名后面。

走的是线上同一条路径：observability.setup.setup_logging 把密钥交给
install_record_factory 装进脱敏名单，safe_text 按名单打码。
"""

from __future__ import annotations

import logging
import unittest

from recordhub.external.observability import logging as observability_logging
from recordhub.external.observability.logging import install_record_factory, safe_text

# 与 composition/settings.py 的凭据一一对应。
OPS_PASSWORD = "some-opspw-value"
OPS_TOKEN = "ops-token-value"
ADMIN_TOKEN = "admin-token-value"
WORKBUDDY_TOKEN = "workbuddy-token-value"
SECRETS = (OPS_PASSWORD, OPS_TOKEN, ADMIN_TOKEN, WORKBUDDY_TOKEN)


class LoggingRedactionTests(unittest.TestCase):
    def setUp(self):
        # 记住现场：脱敏名单与记录工厂都是进程级全局，测完还原。
        self._secrets = observability_logging._secrets
        self._release = observability_logging._release
        self._factory = logging.getLogRecordFactory()
        self.addCleanup(self._restore)

        install_record_factory("test-release", SECRETS)

    def _restore(self):
        observability_logging._secrets = self._secrets
        observability_logging._release = self._release
        logging.setLogRecordFactory(self._factory)

    def test_secret_values_are_masked(self):
        """口令值本身出现在任何位置都要打码。"""
        self.assertEqual("[REDACTED]", safe_text(OPS_PASSWORD))
        self.assertEqual("[REDACTED]", safe_text(OPS_TOKEN))
        self.assertEqual("[REDACTED]", safe_text(ADMIN_TOKEN))
        self.assertEqual("[REDACTED]", safe_text(WORKBUDDY_TOKEN))

    def test_secret_values_inside_messages_are_masked(self):
        message = f"ops 登录失败，密码是 {OPS_PASSWORD}，请检查配置"
        masked = safe_text(message)
        self.assertNotIn(OPS_PASSWORD, masked)
        self.assertIn("[REDACTED]", masked)

    def test_named_credentials_are_masked(self):
        """凭据名后面的值也要打码，哪怕这个值不在名单里。"""
        for name in ("ops_token", "ops_password", "admin_token", "workbuddy_token"):
            with self.subTest(name=name):
                masked = safe_text(f"{name}=value-not-in-list")
                self.assertEqual(f"{name}=[REDACTED]", masked)
                self.assertNotIn("value-not-in-list", masked)


if __name__ == "__main__":
    unittest.main()
