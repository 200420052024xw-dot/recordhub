"""网页端登录：姓名 + 手机号后四位。"""

from __future__ import annotations

import re

from recordhub.internal.organization import OrganizationDirectory, Person

_NON_DIGIT = re.compile(r"\D+")


def mobile_tail(mobile: str | None, length: int = 4) -> str:
    """手机号去掉非数字后的末几位；号码位数不够时返回空串。"""
    digits = _NON_DIGIT.sub("", mobile or "")
    return digits[-length:] if len(digits) >= length else ""


class WebSignIn:
    """按姓名和手机号后四位认出一个人。

    重名、或后四位相同的几个人，一律认不出：宁可登录失败，也不猜是谁。
    """

    def __init__(self, *, organization: OrganizationDirectory) -> None:
        self.organization = organization

    def sign_in(self, name: str, code: str) -> Person | None:
        wanted_name = (name or "").strip()
        wanted_code = (code or "").strip()
        if not wanted_name or not wanted_code:
            return None
        matches = [
            person
            for person in self.organization.get().persons_named(wanted_name)
            if mobile_tail(person.mobile) == wanted_code
        ]
        return matches[0] if len(matches) == 1 else None
