"""登录会话：HMAC 签名的 cookie，不落库。

写法与 ``external/api/cursor.py`` 一致：base64url 的 JSON 负载加一段
HMAC-SHA256 签名。密钥来自 ``RECORDHUB_WEB_SESSION_SECRET``。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

COOKIE_NAME = "rh_session"
DEFAULT_TTL_SECONDS = 30 * 24 * 3600


class SessionError(ValueError):
    pass


def issue(
    person_id: str,
    secret: str,
    *,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    now: float | None = None,
) -> str:
    started = now if now is not None else time.time()
    payload = {"p": person_id, "e": int(started + ttl_seconds)}
    body = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return f"{body}.{_sign(body, secret)}"


def verify(token: str, secret: str, *, now: float | None = None) -> str:
    """返回 person_id；格式不对、签名不对或已过期都抛 SessionError。"""
    try:
        body, signature = token.split(".", 1)
    except ValueError as exc:
        raise SessionError("invalid_session") from exc
    if not hmac.compare_digest(signature, _sign(body, secret)):
        raise SessionError("invalid_session")
    try:
        padding = "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(body + padding))
        person_id = str(payload["p"])
        expires_at = int(payload["e"])
    except (ValueError, KeyError, TypeError) as exc:
        raise SessionError("invalid_session") from exc
    current = now if now is not None else time.time()
    if not person_id or expires_at <= current:
        raise SessionError("expired_session")
    return person_id


def _sign(body: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        body.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
