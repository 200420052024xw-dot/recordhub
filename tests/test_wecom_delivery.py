from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from recordhub.external.errors import ProviderApiError, TransportError
from recordhub.external.wecom.delivery import WeComNotificationSender
from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.notification import DeliveryContext, DeliveryMode, NotificationRequest


class FakeWeCom:
    def __init__(self, *, error: Exception | None = None, response: dict | None = None) -> None:
        self.error = error
        self.response = response or {"errcode": 0, "errmsg": "ok"}
        self.calls: list[tuple[str, str, str]] = []

    def send_text(self, to_user, content, *, account="default", idempotency_key=None):
        self.calls.append((account, to_user, content))
        error, self.error = self.error, None  # 只抛一次，之后成功
        if error is not None:
            raise error
        return self.response


def request(key="test:REVIEW:M1", *, created=None, send_date=None) -> NotificationRequest:
    # 时间跟随真实时钟：台账压制逻辑拿真实 now() 比对，钉死日期会随时间推移变成时间炸弹。
    now = datetime.now(UTC)
    today = now.astimezone(SHANGHAI).date()
    return NotificationRequest(
        key=key,
        target_date=today - timedelta(days=1),
        created_at=created or now,
        send_date=send_date or today,
        receive_account="corp-b",
        receive_id="wangbu",
        message="请评价昨日日志",
        workflow="worklog",
        message_type="review",
    )


class WeComDeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.wecom = FakeWeCom()
        self.sender = WeComNotificationSender(self.wecom, self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_first_send_records_the_ledger(self):
        result = self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        self.assertEqual("sent", result.status)
        self.assertEqual([("corp-b", "wangbu", "请评价昨日日志")], self.wecom.calls)
        ledger = (self.root / "notification_delivery.json").read_text(encoding="utf-8")
        self.assertIn('"sent"', ledger)

    def test_same_key_is_not_sent_twice(self):
        self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        result = self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        self.assertEqual("already_sent", result.status)
        self.assertEqual(1, len(self.wecom.calls))

    def test_message_older_than_activation_is_suppressed(self):
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC)
        old = request(created=datetime(2020, 1, 1, tzinfo=UTC))
        result = self.sender.send(old, context)
        self.assertEqual("suppressed", result.status)
        self.assertEqual([], self.wecom.calls)

    def test_send_date_in_the_past_is_suppressed(self):
        context = DeliveryContext(mode=DeliveryMode.AUTOMATIC)
        stale = request(send_date=datetime.now(UTC).astimezone(SHANGHAI).date() - timedelta(days=4))
        result = self.sender.send(stale, context)
        self.assertEqual("suppressed", result.status)
        self.assertEqual([], self.wecom.calls)

    def test_capture_mode_records_without_sending(self):
        context = DeliveryContext(mode=DeliveryMode.CAPTURE)
        result = self.sender.send(request(), context)
        self.assertEqual("suppressed", result.status)
        self.assertEqual([], self.wecom.calls)
        ledger = (self.root / "notification_delivery.json").read_text(encoding="utf-8")
        self.assertIn("suppressed", ledger)

    def test_provider_error_marks_failure_definitely(self):
        self.wecom.error = ProviderApiError("wecom", "userid not found", code=81013)
        result = self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        self.assertEqual("failed", result.status)
        ledger = (self.root / "notification_delivery.json").read_text(encoding="utf-8")
        self.assertIn("userid not found", ledger)

    def test_transport_error_keeps_attempting_for_retry(self):
        self.wecom.error = TransportError("connection refused")
        result = self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        self.assertEqual("failed", result.status)
        self.assertEqual("unknown_delivery_result", result.reason)
        retry = self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        self.assertEqual("unknown_delivery_result", retry.reason)
        self.assertEqual(1, len(self.wecom.calls))

    def test_stale_attempting_requires_confirmation_to_retry(self):
        self.wecom.error = TransportError("connection refused")
        self.sender.send(request(), DeliveryContext(mode=DeliveryMode.AUTOMATIC))
        # 直接把台账里的 attempting 时间改到 2 小时前
        path = self.root / "notification_delivery.json"
        document = __import__("json").loads(path.read_text(encoding="utf-8"))
        document["messages"][request().key]["updated_at"] = (
            datetime.now(UTC) - timedelta(hours=2)
        ).isoformat()
        path.write_text(__import__("json").dumps(document), encoding="utf-8")
        without_confirm = self.sender.send(request(), DeliveryContext(mode=DeliveryMode.MANUAL))
        self.assertEqual("failed", without_confirm.status)
        with_confirm = self.sender.send(
            request(), DeliveryContext(mode=DeliveryMode.MANUAL, confirm_unsent=True)
        )
        self.assertEqual("sent", with_confirm.status)


if __name__ == "__main__":
    unittest.main()
