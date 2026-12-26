"""/api/system: 桌面契约、重启、版本检查."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from amane.api.routes import API_PREFIX
from amane.api.routes.system import EXIT_RESTART
from amane.config import HotSettings
from amane.release import ReleaseSnapshot
from amane.server import EXIT_RESTART as SERVER_EXIT_RESTART
from tests.api.conftest import make_app

if TYPE_CHECKING:
    from pathlib import Path

    from httpx2 import AsyncClient as HttpxClient


@asynccontextmanager
async def _supervised_app(tmp_path: Path) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    app = make_app(HotSettings(), tmp_path / "data", tmp_path / "logs", tmp_path / "files", supervised=True)
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            yield app, client
    finally:
        await ctx.__aexit__(None, None, None)


@pytest.mark.asyncio(loop_scope="function")
async def test_desktop_info(client: HttpxClient) -> None:
    resp = await client.get("system/desktop")
    assert resp.status_code == 200
    data = resp.json()
    assert data["version"]
    assert data["data_dir"].endswith("data")
    assert data["supervised"] is False
    health = await client.get("health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert "version" in health.json()


@pytest.mark.asyncio(loop_scope="function")
async def test_desktop_supervised_when_flag_set(tmp_path: Path) -> None:
    async with _supervised_app(tmp_path) as (_app, client):
        resp = await client.get("system/desktop")
        assert resp.status_code == 200
        assert resp.json()["supervised"] is True


@pytest.mark.asyncio(loop_scope="function")
async def test_restart_unavailable_without_supervisor(client: HttpxClient) -> None:
    resp = await client.post("system/restart")
    assert resp.status_code == 403
    assert resp.json()["detail"] == "未受监督, 不允许重启"


@pytest.mark.asyncio(loop_scope="function")
async def test_restart_sets_exit_code_when_supervised(tmp_path: Path) -> None:
    assert EXIT_RESTART == SERVER_EXIT_RESTART
    async with _supervised_app(tmp_path) as (app, client):
        resp = await client.post("system/restart")
        assert resp.status_code == 202
        assert app.state.exit_code == EXIT_RESTART


@pytest.mark.asyncio(loop_scope="function")
async def test_check_release(client: HttpxClient, app: FastAPI) -> None:
    cases: list[tuple[ReleaseSnapshot, dict[str, object]]] = [
        (ReleaseSnapshot(None, None), {"latest": None, "html_url": None, "newer": False}),
        (
            ReleaseSnapshot("v99.0.0", "https://github.com/sqzw-x/amane/releases/tag/v99.0.0"),
            {
                "latest": "v99.0.0",
                "html_url": "https://github.com/sqzw-x/amane/releases/tag/v99.0.0",
                "newer": True,
            },
        ),
    ]
    for snapshot, expect in cases:

        async def _fetch(
            *, proxy: str | None = None, url: str | None = None, _snap: ReleaseSnapshot = snapshot
        ) -> ReleaseSnapshot:
            return _snap

        app.state.runtime.release_checker.fetch = _fetch
        resp = await client.get("system/release")
        assert resp.status_code == 200
        data = resp.json()
        assert data["current"]
        for key, value in expect.items():
            assert data[key] == value


@pytest.mark.asyncio(loop_scope="function")
async def test_release_proxy_follows_release_use_proxy(client: HttpxClient, app: FastAPI) -> None:
    seen: list[str | None] = []

    async def _fetch(*, proxy: str | None = None, url: str | None = None) -> ReleaseSnapshot:
        seen.append(proxy)
        return ReleaseSnapshot(None, None)

    app.state.runtime.release_checker.fetch = _fetch
    assert (await client.get("system/release")).status_code == 200
    assert seen and seen[-1] is None
    resp = await client.patch("config", json={"network": {"proxy": "http://127.0.0.1:7890"}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen and seen[-1] is None  # release_use_proxy 默认 false
    resp = await client.patch("config", json={"network": {"release_use_proxy": True}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen and seen[-1] == "http://127.0.0.1:7890"
    resp = await client.patch("config", json={"network": {"release_use_proxy": False}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen and seen[-1] is None
    # network.proxy 置空且开关开启 → None
    resp = await client.patch("config", json={"network": {"proxy": None, "release_use_proxy": True}})
    assert resp.status_code == 200
    assert (await client.get("system/release")).status_code == 200
    assert seen and seen[-1] is None


@pytest.mark.asyncio(loop_scope="function")
async def test_release_proxy_empty_string_normalized(client: HttpxClient, app: FastAPI) -> None:
    seen: list[str | None] = []

    async def _fetch(*, proxy: str | None = None, url: str | None = None) -> ReleaseSnapshot:
        seen.append(proxy)
        return ReleaseSnapshot(None, None)

    app.state.runtime.release_checker.fetch = _fetch
    # 模拟绕过加载期校验的未归一化空串
    app.state.runtime.config.hot.network.proxy = ""
    app.state.runtime.config.hot.network.release_use_proxy = True
    assert (await client.get("system/release")).status_code == 200
    assert seen and seen[-1] is None
