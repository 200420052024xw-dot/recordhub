"""WeCom (企业微信) self-built app client.

两个企业主体共用同一套业务数据：每个账户（org_person.wecom_account）一套
corpid/secret/agentid。access_token 按账户缓存，官方有效期 7200 秒，
这里提前 300 秒视为过期，42001（token 失效）时强制刷新重发一次。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from recordhub.external.errors import ProviderApiError, TransportError
from recordhub.external.http.transport import HttpTransport
from recordhub.external.wecom.bot import WeComBotClient

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://qyapi.weixin.qq.com"
TOKEN_TTL_SECONDS = 7200
TOKEN_REFRESH_MARGIN_SECONDS = 300
# 42001 = access_token expired；只有它值得用新 token 原地重发一次。
TOKEN_EXPIRED = 42001


@dataclass(frozen=True, slots=True)
class WeComAccount:
    corp_id: str
    secret: str
    agent_id: int


class WeComClient:
    def __init__(
        self,
        accounts: dict[str, WeComAccount],
        transport: HttpTransport,
        *,
        base_url: str = DEFAULT_BASE_URL,
        bots: WeComBotClient | None = None,
    ) -> None:
        self._accounts = dict(accounts)
        self._transport = transport
        self._base_url = base_url.rstrip("/")
        self._lock = threading.RLock()
        self._tokens: dict[str, tuple[str, float]] = {}
        self._bots = bots

    def send_text(
        self,
        to_user: str,
        content: str,
        *,
        account: str = "default",
        idempotency_key: str | None = None,
    ) -> dict:
        """发文本消息；touser 可用 | 分隔多人。返回企微响应 dict。"""
        if self._bots is not None and account in self._bots.sessions:
            return self._bots.send_text(to_user, content, account=account, idempotency_key=idempotency_key)
        payload: dict = {
            "touser": to_user,
            "msgtype": "text",
            "agentid": self._account(account).agent_id,
            "text": {"content": content},
        }
        if idempotency_key:
            payload["enable_id_trans"] = 1
        token = self._token(account)
        response = self._send(token, account, payload)
        if response.get("errcode") == TOKEN_EXPIRED:
            logger.info("wecom_token_expired_refresh account=%s", account)
            self._invalidate(account)
            response = self._send(self._token(account, force=True), account, payload)
        errcode = int(response.get("errcode", -1))
        if errcode != 0:
            raise ProviderApiError(
                "wecom",
                f"企微消息发送失败：{response.get('errmsg', '未知错误')}",
                code=errcode,
                details=response,
            )
        if response.get("invaliduser") or response.get("unlicenseduser"):
            raise ProviderApiError("wecom", "企微拒绝部分或全部收件人，请核对成员账号及应用可见范围", details=response)
        return response

    def close(self) -> None:
        if self._bots is not None:
            self._bots.close()

    # ------------------------------------------------------------------ 内部

    def _account(self, name: str) -> WeComAccount:
        try:
            return self._accounts[name]
        except KeyError:
            raise KeyError(f"未配置企业微信主体：{name}") from None

    def _send(self, token: str, account: str, payload: dict) -> dict:
        response = self._transport.request(
            "POST",
            f"{self._base_url}/cgi-bin/message/send",
            query={"access_token": token},
            json_body=payload,
        )
        return self._json(response, f"message/send account={account}")

    def _token(self, account: str, *, force: bool = False) -> str:
        with self._lock:
            cached = self._tokens.get(account)
            now = time.monotonic()
            if not force and cached is not None and now < cached[1]:
                return cached[0]
            config = self._account(account)
            response = self._transport.request(
                "GET",
                f"{self._base_url}/cgi-bin/gettoken",
                query={"corpid": config.corp_id, "corpsecret": config.secret},
            )
            body = self._json(response, f"gettoken account={account}")
            token = str(body.get("access_token", ""))
            if not token:
                raise ProviderApiError(
                    "wecom",
                    f"企微 access_token 获取失败：{body.get('errmsg', '响应缺少 access_token')}",
                    code=body.get("errcode"),
                    details=body,
                )
            expires_in = int(body.get("expires_in", TOKEN_TTL_SECONDS))
            self._tokens[account] = (
                token,
                now + max(expires_in - TOKEN_REFRESH_MARGIN_SECONDS, 60),
            )
            return token

    def _invalidate(self, account: str) -> None:
        with self._lock:
            self._tokens.pop(account, None)

    @staticmethod
    def _json(response, context: str) -> dict:
        if not isinstance(response.data, dict):
            raise TransportError(f"企微接口返回非 JSON：{context}")
        return response.data
