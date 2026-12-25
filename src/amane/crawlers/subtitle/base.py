"""字幕源基类: 统一限流与有界下载包装, 重试预算集中在 handler."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from aiolimiter import AsyncLimiter

if TYPE_CHECKING:
    from pathlib import Path

    from ...config import SubtitleSourceConfig
    from ...net.http import WebClient
    from .models import SubtitleCandidate, SubtitleFile


class SubtitleSource(ABC):
    """在线字幕源接口: 每次出站都取得本源限流许可, 且不自行重试 (``max_attempts=1``)."""

    def __init__(self, web_client: WebClient, config: SubtitleSourceConfig) -> None:
        self._web = web_client
        self.config = config
        self._limiter = AsyncLimiter(1, 1 / config.rate_limit)

    @property
    def source_id(self) -> str:
        return self.config.id

    def _cookies(self) -> dict[str, str]:
        return {}

    def _use_proxy(self) -> bool:
        return self.config.use_proxy

    async def _get_text(self, url: str, *, headers: dict[str, str] | None = None) -> str:
        """经限流取 HTML 文本; 单次尝试, 不在此处重试."""
        async with self._limiter:
            resp = await self._web.request(
                "GET",
                url,
                headers=headers,
                cookies=self._cookies(),
                use_proxy=self._use_proxy(),
                max_attempts=1,
            )
        return resp.text

    async def _download(
        self,
        url: str,
        dest: Path,
        *,
        headers: dict[str, str] | None = None,
        max_bytes: int,
    ) -> bool:
        """经限流做有界流式下载; 单次尝试, 不在此处重试."""
        async with self._limiter:
            return await self._web.download_bounded(
                url,
                dest,
                headers=headers,
                cookies=self._cookies(),
                use_proxy=self._use_proxy(),
                max_bytes=max_bytes,
            )

    def validate_ref(self, ref: dict[str, str]) -> dict[str, str]:
        """校验候选 ref 并返回原 ref; 默认不校验, 需要拒绝非法 ref 的源覆写."""
        return ref

    @abstractmethod
    async def search(self, number: str) -> list[SubtitleCandidate]: ...

    @abstractmethod
    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile: ...
