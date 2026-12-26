"""播放反代开关: 主机 StreamClient 按 network.playback_use_proxy 走代理; bootstrap 与 _rebuild 两处一致."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any

import pytest
from httpx2 import ASGITransport
from httpx2 import AsyncClient as HttpxAsyncClient

from amane.api.routes import API_PREFIX
from amane.config import HotSettings
from amane.playback import PlaybackFactory as RealPlaybackFactory
from tests.api.conftest import make_app

if TYPE_CHECKING:
    from pathlib import Path

_PROXY = "http://127.0.0.1:7890"


async def _open_app(
    tmp_path: Path, hot: HotSettings
) -> tuple[AbstractAsyncContextManager[object, bool | None], HttpxAsyncClient]:
    app = make_app(hot, tmp_path / "data", tmp_path / "logs", tmp_path / "files")
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    transport = ASGITransport(app=app)
    client = HttpxAsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/")
    return ctx, client


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("proxy", "sw", "expected"),
    [
        (_PROXY, False, None),
        (_PROXY, True, _PROXY),
        (None, True, None),
    ],
    ids=["default_off", "on", "on_without_global_proxy"],
)
async def test_bootstrap_playback_proxy_follows_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proxy: str | None, sw: bool, expected: str | None
) -> None:
    bootstrap_seen: list[str | None] = []

    def recording(*args: Any, **kwargs: Any) -> RealPlaybackFactory:
        bootstrap_seen.append(kwargs["proxy"])
        return RealPlaybackFactory(*args, **kwargs)

    monkeypatch.setattr("amane.app.bootstrap.PlaybackFactory", recording)
    hot = HotSettings.model_validate({"network": {"proxy": proxy, "playback_use_proxy": sw}})
    ctx, client = await _open_app(tmp_path, hot)
    try:
        assert bootstrap_seen and bootstrap_seen[-1] == expected
    finally:
        await client.aclose()
        await ctx.__aexit__(None, None, None)


@pytest.mark.asyncio(loop_scope="function")
async def test_rebuild_playback_proxy_follows_switch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime_seen: list[str | None] = []

    def recording(*args: Any, **kwargs: Any) -> RealPlaybackFactory:
        runtime_seen.append(kwargs["proxy"])
        return RealPlaybackFactory(*args, **kwargs)

    monkeypatch.setattr("amane.app.runtime.PlaybackFactory", recording)
    hot = HotSettings.model_validate({"network": {"proxy": _PROXY}})
    ctx, client = await _open_app(tmp_path, hot)
    try:
        resp = await client.patch("config", json={"network": {"playback_use_proxy": True}})
        assert resp.status_code == 200
        assert runtime_seen and runtime_seen[-1] == _PROXY
        resp = await client.patch("config", json={"network": {"proxy": None, "playback_use_proxy": True}})
        assert resp.status_code == 200
        assert runtime_seen[-1] is None
        resp = await client.patch("config", json={"network": {"proxy": _PROXY, "playback_use_proxy": False}})
        assert resp.status_code == 200
        assert runtime_seen[-1] is None
    finally:
        await client.aclose()
        await ctx.__aexit__(None, None, None)
