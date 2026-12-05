"""业务通知投递：企微自建应用 + 本地幂等台账。

台账（notification_delivery.json）解决三件事：
1. 同一 key 不重复发送（调度重试、管理员手滑重发）。
2. 升级启用时刻之前的历史请求一律压制，避免上线当天重放旧日期造成轰炸。
3. 发送结果不明（网络断、超时）时保留 attempting 状态，管理员确认后才能重发。
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from recordhub.external.errors import ProviderApiError, TransportError
from recordhub.external.persistence.file_state import FileStateStore
from recordhub.internal.kernel import SHANGHAI
from recordhub.internal.notification import (
    DeliveryContext,
    DeliveryMode,
    DeliveryResult,
    NotificationSender,
    NotificationRequest,
)


class AdminAlertMessenger:
    """管理员告警走指定主体的适配层：alerts.py 只认 send_text(recipient, text)。"""

    def __init__(self, wecom, account: str) -> None:
        self.wecom = wecom
        self.account = account

    def send_text(self, recipient: str, text: str, *, idempotency_key: str | None = None) -> dict:
        return self.wecom.send_text(
            recipient, text, account=self.account, idempotency_key=idempotency_key
        )


class WeComNotificationSender(NotificationSender):
    def __init__(self, wecom, state_dir: str | Path) -> None:
        self.wecom = wecom
        self.path = Path(state_dir) / "notification_delivery.json"
        self._lock = threading.RLock()
        if not self.path.exists():
            FileStateStore.write_json(
                self.path,
                {
                    "schema_version": 1,
                    "activated_at": datetime.now(UTC).isoformat(),
                    "messages": {},
                },
            )

    def send(
        self,
        request: NotificationRequest,
        context: DeliveryContext,
    ) -> DeliveryResult:
        with self._lock:
            document = self._read()
            activated_at = datetime.fromisoformat(document["activated_at"])
            previous = document["messages"].get(request.key)
            if previous and previous.get("status") == "sent":
                return DeliveryResult(
                    key=request.key,
                    status="already_sent",
                    message_id=previous.get("message_id"),
                )
            now = datetime.now(UTC)
            manual = context.mode == DeliveryMode.MANUAL
            capture = context.mode == DeliveryMode.CAPTURE
            if capture or (
                not manual
                and (
                    request.created_at <= activated_at
                    or request.send_date < now.astimezone(SHANGHAI).date()
                )
            ):
                if previous is None:
                    document["messages"][request.key] = {
                        "status": "suppressed",
                        "reason": "historical_notification",
                        "updated_at": now.isoformat(),
                    }
                    self._write(document)
                return DeliveryResult(
                    key=request.key,
                    status="suppressed",
                    reason="historical_notification",
                )
            if previous and previous.get("status") == "attempting":
                elapsed = now - datetime.fromisoformat(previous["updated_at"])
                if elapsed >= timedelta(hours=1) and not context.confirm_unsent:
                    return DeliveryResult(
                        key=request.key,
                        status="failed",
                        reason="unknown_delivery_result",
                    )
            document["messages"][request.key] = {
                "status": "attempting",
                "target_date": request.target_date.isoformat(),
                "account": request.receive_account,
                "receive_id": request.receive_id,
                "message": request.message,
                "workflow": request.workflow,
                "message_type": request.message_type,
                "kind": request.kind,
                "manual": manual,
                "attempts": int((previous or {}).get("attempts", 0)) + 1,
                "updated_at": now.isoformat(),
            }
            self._write(document)
            try:
                self.wecom.send_text(
                    request.receive_id,
                    request.message,
                    account=request.receive_account,
                    idempotency_key=request.key,
                )
            except ProviderApiError as exc:
                document["messages"][request.key].update(
                    status="failed",
                    error=str(exc),
                    updated_at=datetime.now(UTC).isoformat(),
                )
                self._write(document)
                return DeliveryResult(key=request.key, status="failed", reason=str(exc))
            except Exception as exc:
                document["messages"][request.key].update(
                    status="attempting",
                    error=str(exc),
                    updated_at=datetime.now(UTC).isoformat(),
                )
                self._write(document)
                return DeliveryResult(
                    key=request.key,
                    status="failed",
                    reason="unknown_delivery_result",
                )
            document["messages"][request.key].update(
                status="sent",
                updated_at=datetime.now(UTC).isoformat(),
            )
            self._write(document)
            return DeliveryResult(key=request.key, status="sent")

    def for_date(self, target_date) -> list[dict]:
        document = self._read()
        return [
            dict(value, key=key)
            for key, value in document["messages"].items()
            if value.get("target_date") == target_date.isoformat()
        ]

    def _read(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _write(self, document: dict) -> None:
        FileStateStore.write_json(self.path, document)
