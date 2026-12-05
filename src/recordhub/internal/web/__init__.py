"""Browser-facing use cases: sign-in and the per-person view of today."""

from recordhub.internal.web.signin import WebSignIn, mobile_tail
from recordhub.internal.web.today import WebTodayService

__all__ = ["WebSignIn", "WebTodayService", "mobile_tail"]
