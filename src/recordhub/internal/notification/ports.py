from __future__ import annotations

from typing import Protocol

from recordhub.internal.notification.models import (
    DeliveryContext,
    DeliveryResult,
    NotificationRequest,
)


class NotificationSender(Protocol):
    def send(
        self,
        request: NotificationRequest,
        context: DeliveryContext,
    ) -> DeliveryResult: ...
