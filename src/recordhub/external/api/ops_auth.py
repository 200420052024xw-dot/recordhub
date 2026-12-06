"""ops 路由组的双因子闸门：Bearer token + 运维密码。

token 走 Authorization 头，密码走 X-Ops-Password 头；两者都在服务端比对。
连续输错密码 5 次锁 10 分钟，锁定期内即便密码正确也进不来。
锁状态存在实例属性里：单进程部署，重启即清零。
"""

from __future__ import annotations

import hmac
import time

from fastapi import HTTPException

# 连续输错密码多少次后上锁。
MAX_FAILURES = 5
# 上锁后拒绝多少秒。
LOCK_SECONDS = 600.0


class OpsGuard:
    """ops 接口的双因子校验；只认令牌，不认人。"""

    def __init__(self, token: str, password: str) -> None:
        self._token = token
        self._password = password
        self._failures = 0
        self._last_failure = 0.0

    def check(self, authorization: str | None, ops_password: str | None) -> None:
        if not self._token:
            raise HTTPException(status_code=503, detail="Endpoint token is not configured")
        supplied = (
            authorization[len("Bearer "):]
            if authorization and authorization.startswith("Bearer ")
            else ""
        )
        if not hmac.compare_digest(supplied.encode(), self._token.encode()):
            raise HTTPException(status_code=401, detail="Invalid bearer token")
        if not self._password:
            raise HTTPException(status_code=503, detail="Ops password is not configured")
        now = time.monotonic()
        if self._failures >= MAX_FAILURES:
            if now - self._last_failure < LOCK_SECONDS:
                raise HTTPException(status_code=403, detail="Ops locked, retry later")
            # 锁到期：重新从零次数开始数。
            self._failures = 0
        if not ops_password or not hmac.compare_digest(
            ops_password.encode(), self._password.encode()
        ):
            self._failures += 1
            self._last_failure = now
            raise HTTPException(status_code=403, detail="Invalid ops password")
        # 密码对了，之前的失败不算数。
        self._failures = 0
