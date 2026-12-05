from __future__ import annotations

import base64
import hashlib
import hmac
import json


class CursorError(ValueError):
    pass


def encode_cursor(offset: int, secret: str) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps({"o": int(offset)}, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    signature = hmac.new(
        secret.encode("utf-8"),
        body.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{body}.{signature}"


def decode_cursor(cursor: str, secret: str) -> int:
    try:
        body, signature = cursor.split(".", 1)
    except ValueError as exc:
        raise CursorError("invalid_cursor") from exc
    expected = hmac.new(
        secret.encode("utf-8"),
        body.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise CursorError("invalid_cursor")
    try:
        padding = "=" * (-len(body) % 4)
        payload = json.loads(base64.urlsafe_b64decode(body + padding))
        offset = int(payload["o"])
    except (ValueError, KeyError, TypeError) as exc:
        raise CursorError("invalid_cursor") from exc
    if offset < 0:
        raise CursorError("invalid_cursor")
    return offset
