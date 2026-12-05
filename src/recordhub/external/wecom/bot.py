from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from uuid import uuid4

from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from recordhub.external.errors import ProviderApiError, TransportError


BOT_ENDPOINT = "wss://openws.work.weixin.qq.com"
IDLE_LIMIT = 20.0


@dataclass(frozen=True, slots=True)
class BotAccount:
    bot_id: str
    secret: str = field(repr=False)


@dataclass(slots=True)
class BotSession:
    account: BotAccount
    lock: threading.Lock = field(default_factory=threading.Lock)
    connection: ClientConnection | None = None
    last_use: float = 0.0


class WeComBotClient:
    def __init__(
        self, accounts: dict[str, BotAccount], *, timeout: float = 10.0,
        connector: Callable = connect,
    ) -> None:
        self.sessions = {name: BotSession(account) for name, account in accounts.items()}
        self.timeout = timeout
        self.connector = connector

    def check_account(self, account: str) -> None:
        session = self.sessions[account]
        with session.lock:
            self._connected(session)

    def send_text(
        self, to_user: str, content: str, *, account: str = "default",
        idempotency_key: str | None = None,
    ) -> dict:
        session = self.sessions[account]
        with session.lock:
            connection = self._connected(session)
            try:
                result = self._request(connection, "aibot_send_msg", {
                    "chatid": to_user, "msgtype": "markdown", "markdown": {"content": content},
                })
            except TransportError:
                self._close(session)
                raise
            session.last_use = time.monotonic()
            return result

    def close(self) -> None:
        for session in self.sessions.values():
            with session.lock:
                self._close(session)

    def _connected(self, session: BotSession) -> ClientConnection:
        if session.connection is not None and time.monotonic() - session.last_use < IDLE_LIMIT:
            return session.connection
        self._close(session)
        try:
            session.connection = self.connector(BOT_ENDPOINT, open_timeout=self.timeout, close_timeout=1)
            self._request(session.connection, "aibot_subscribe", {
                "bot_id": session.account.bot_id, "secret": session.account.secret,
            })
        except (ProviderApiError, TransportError, OSError, WebSocketException) as error:
            self._close(session)
            if isinstance(error, ProviderApiError):
                raise
            raise ProviderApiError("wecom", "企微机器人连接或认证请求未完成") from None
        session.last_use = time.monotonic()
        return session.connection

    @staticmethod
    def _close(session: BotSession) -> None:
        if session.connection is not None:
            session.connection.close()
            session.connection = None

    def _request(self, connection: ClientConnection, command: str, body: dict) -> dict:
        identifier = f"{command}_{uuid4().hex}"
        deadline = time.monotonic() + self.timeout
        try:
            connection.send(json.dumps({"cmd": command, "headers": {"req_id": identifier}, "body": body}))
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                reply = json.loads(connection.recv(timeout=remaining))
                if not isinstance(reply, dict) or (reply.get("headers") or {}).get("req_id") != identifier:
                    continue
                code = int(reply["errcode"])
                break
        except (OSError, WebSocketException, ValueError, KeyError, TypeError, AttributeError):
            raise TransportError("企微机器人未返回有效回执") from None
        if code:
            raise ProviderApiError("wecom", f"企微机器人拒绝{command}（错误码 {code}）", code=code)
        return reply
