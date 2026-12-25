"""SubtitleSourceState 冷却、cookie 指纹与 SubtitleSource 统一包装."""

import hashlib
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock

import pytest

from amane.config import SubtitleSourceConfig
from amane.crawlers.subtitle.base import SubtitleSource
from amane.crawlers.subtitle.models import SubtitleCandidate, SubtitleFile
from amane.crawlers.subtitle.state import SubtitleSourceState

if TYPE_CHECKING:
    from amane.net.http import WebClient


def test_cooldown_checked_and_expires() -> None:
    now = 100.0
    state = SubtitleSourceState(clock=lambda: now)
    state.cooldown("avsubtitles", 60, cookie=None)
    assert state.is_cooling("avsubtitles", cookie=None) is True
    now = 159.999
    assert state.is_cooling("avsubtitles", cookie=None) is True
    now = 160.0
    assert state.is_cooling("avsubtitles", cookie=None) is False


def test_cookie_change_invalidates_cooldown() -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", 3600, cookie=None)
    assert state.is_cooling("avsubtitles", cookie="PHPSESSID=x") is False
    # 指纹不符的条目已被清理: 原匿名冷却不再生效
    assert state.is_cooling("avsubtitles", cookie=None) is False


@pytest.mark.parametrize("cookie_value", [None, "PHPSESSID=a", "PHPSESSID=b"])
def test_reconcile_only_clears_changed_fingerprint(cookie_value: str | None) -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", 3600, cookie="PHPSESSID=a")
    state.reconcile({"avsubtitles": cookie_value})
    expected_cooling = cookie_value == "PHPSESSID=a"
    assert state.is_cooling("avsubtitles", cookie="PHPSESSID=a") is expected_cooling


def test_reconcile_keeps_anonymous_cooldown() -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", 3600, cookie=None)
    state.reconcile({"avsubtitles": None})
    assert state.is_cooling("avsubtitles", cookie=None) is True


def test_reconcile_clears_deleted_source() -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", 3600, cookie="PHPSESSID=a")
    state.cooldown("subtitlecat", 3600, cookie=None)
    state.reconcile({"avsubtitles": "PHPSESSID=a"})
    assert state.is_cooling("avsubtitles", cookie="PHPSESSID=a") is True
    assert state.is_cooling("subtitlecat", cookie=None) is False


def test_reconcile_empty_mapping_clears_all() -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", 3600, cookie=None)
    state.reconcile({})
    assert state.is_cooling("avsubtitles", cookie=None) is False


@pytest.mark.parametrize("seconds", [0, -1])
def test_cooldown_zero_seconds_not_cooling(seconds: int) -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", seconds, cookie=None)
    assert state.is_cooling("avsubtitles", cookie=None) is False


def test_clear_removes_entry() -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    state.cooldown("avsubtitles", 60, cookie="PHPSESSID=a")
    state.cooldown("subtitlecat", 60, cookie=None)
    state.clear("avsubtitles")
    assert state.is_cooling("avsubtitles", cookie="PHPSESSID=a") is False
    assert state.is_cooling("subtitlecat", cookie=None) is True
    state.clear("avsubtitles")  # 重复清理幂等


def test_state_stores_hashed_cookie_fingerprint() -> None:
    state = SubtitleSourceState(clock=lambda: 100.0)
    secret = "PHPSESSID=topsecret"
    state.cooldown("avsubtitles", 60, cookie=secret)
    state.cooldown("subtitlecat", 60, cookie=None)
    assert state._entries["avsubtitles"][1] == hashlib.sha256(secret.encode()).hexdigest()
    assert state._entries["subtitlecat"][1] == "anon"
    assert secret not in repr(state._entries)


class _RecordingLimiter:
    """记录进入次数的异步上下文管理器, 替换 AsyncLimiter 以断言出站均经过限流."""

    def __init__(self) -> None:
        self.entries = 0

    async def __aenter__(self) -> None:
        self.entries += 1

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


class _TestSource(SubtitleSource):
    def __init__(
        self,
        web_client: WebClient,
        config: SubtitleSourceConfig,
        *,
        cookies: dict[str, str] | None = None,
    ) -> None:
        super().__init__(web_client, config)
        self._cookies_value = dict(cookies or {})

    def _cookies(self) -> dict[str, str]:
        return self._cookies_value

    async def search(self, number: str) -> list[SubtitleCandidate]:
        return []

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        raise NotImplementedError


@pytest.mark.asyncio(loop_scope="function")
async def test_source_wrappers_enter_limiter_and_set_max_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SubtitleSourceConfig(
        id="avsubtitles",
        kind="avsubtitles",
        name="AVSubtitles",
        cookie="PHPSESSID=abc",
        use_proxy=False,
        rate_limit=100.0,
    )
    web = AsyncMock()
    web.request.return_value = SimpleNamespace(text="<html/>")
    web.download_bounded.return_value = True
    source = _TestSource(cast("WebClient", web), config, cookies={"PHPSESSID": "abc"})
    limiter = _RecordingLimiter()
    monkeypatch.setattr(source, "_limiter", limiter)

    assert source.source_id == "avsubtitles"
    assert source._use_proxy() is False

    headers = {"Referer": "https://example.test/movie"}
    text = await source._get_text("https://example.test/page", headers=headers)
    assert text == "<html/>"
    assert limiter.entries == 1
    web.request.assert_awaited_once_with(
        "GET",
        "https://example.test/page",
        headers=headers,
        cookies={"PHPSESSID": "abc"},
        use_proxy=False,
        max_attempts=1,
    )

    dest = tmp_path / "subtitle.zip"
    downloaded = await source._download(
        "https://example.test/download.zip",
        dest,
        headers=headers,
        max_bytes=1024,
    )
    assert downloaded is True
    assert limiter.entries == 2
    web.download_bounded.assert_awaited_once_with(
        "https://example.test/download.zip",
        dest,
        headers=headers,
        cookies={"PHPSESSID": "abc"},
        use_proxy=False,
        max_bytes=1024,
    )
