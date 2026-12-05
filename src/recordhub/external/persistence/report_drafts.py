"""报告草稿的短时缓存。

部长每开一次页面都会触发一次草稿查询。
同一分钟内重复读取直接用缓存，避免把数据库当成缓存查。
"""

from __future__ import annotations

import time
from collections.abc import Callable

from recordhub.internal.periodic_analysis.models import ReportDraft
from recordhub.internal.periodic_analysis.ports import ReportDraftStore


class CachedReportDraftStore:
    def __init__(
        self,
        inner: ReportDraftStore,
        *,
        ttl_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.inner = inner
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._cache: dict[str, tuple[float, list[ReportDraft]]] = {}

    def pending_drafts(self, kind: str) -> list[ReportDraft]:
        now = self.clock()
        cached = self._cache.get(kind)
        if cached is not None and now - cached[0] < self.ttl_seconds:
            return list(cached[1])
        drafts = list(self.inner.pending_drafts(kind))
        self._cache[kind] = (now, drafts)
        return list(drafts)

    def invalidate(self, kind: str | None = None) -> None:
        if kind is None:
            self._cache.clear()
        else:
            self._cache.pop(kind, None)
