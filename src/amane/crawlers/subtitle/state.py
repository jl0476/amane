"""字幕源会话级冷却状态: 按 ``(source_id, cookie 指纹)`` 记录, 不存 cookie 明文."""

from __future__ import annotations

import hashlib
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def _cookie_fp(cookie: str | None) -> str:
    """匿名统一为 ``"anon"``, 已配置 cookie 取 sha256 摘要, 避免状态持有明文."""
    if not cookie:
        return "anon"
    return hashlib.sha256(cookie.encode()).hexdigest()


class SubtitleSourceState:
    """按来源记录冷却截止与 cookie 指纹; 指纹不符或到期即失效并清掉陈旧条目."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, tuple[float, str]] = {}

    def is_cooling(self, source_id: str, *, cookie: str | None) -> bool:
        entry = self._entries.get(source_id)
        if entry is None:
            return False
        until, fingerprint = entry
        if self._clock() >= until or fingerprint != _cookie_fp(cookie):
            del self._entries[source_id]
            return False
        return True

    def cooldown(self, source_id: str, seconds: float, *, cookie: str | None) -> None:
        if seconds <= 0:
            return
        self._entries[source_id] = (self._clock() + seconds, _cookie_fp(cookie))

    def clear(self, source_id: str) -> None:
        self._entries.pop(source_id, None)

    def reconcile(self, cookies: Mapping[str, str | None]) -> None:
        """配置重建后对账: 先清已删除来源, 再清 cookie 指纹已变化的来源."""
        for source_id in list(self._entries):
            if source_id not in cookies:
                self.clear(source_id)
        for source_id, cookie in cookies.items():
            entry = self._entries.get(source_id)
            if entry is not None and entry[1] != _cookie_fp(cookie):
                self.clear(source_id)
