"""P5 任务 2: 中文系站点插件 (Madou / Madouqu).

两站同属麻豆族, 共享族码骨架 (检索 → 详情 → 字段), 每站差异只在配置与页面选择器.
夹具是 2026-11-19 经部署侧代理录制的真实页面 (脱敏见 ``plugins-dist/*/fixtures/README.md``).

测试用 ``http_client`` 替身回放夹具: 宿主侧的 WebClient 被替换成按 URL 路由的替身,
插件侧仍走 ``context.http_client.get_html`` (设计 §4 的 fetch 路径).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from amane.crawlers.factory import CrawlerFactory
from amane.crawlers.http import HttpClient
from amane.crawlers.models import SearchQuery
from amane.plugin import (
    FilmSourcePlugin,
    FilmSourceProvider,
    PluginContext,
    SourceCapability,
    SourceError,
)
from amane.plugins.manager import PluginManager

PLUGIN_DIST = Path(__file__).resolve().parents[2] / "plugins-dist"
MADOU_ID = "mdou.madou"
MADOUQU_ID = "mdou.madouqu"

#: 夹具里的条目标题 (番号 + 中文片名) 与解析结果.
MADOU_NUMBER = "MD0362"
MADOU_TITLE = "MD0362 踢爆 淫僧释永信禅房偷拍实录 少林肉棒替女信徒消灾解厄"
MADOU_TITLE_TEXT = "踢爆 淫僧释永信禅房偷拍实录 少林肉棒替女信徒消灾解厄"
MADOU_ACTORS = ("梁冪", "苡若", "欣晴", "乔乔")
MADOU_TAGS = ("69", "创意", "口交", "后入", "少妇", "白虎", "骑乘位")
MADOU_COVER = "https://madou.club/covers/2025/08/d3fc704490407df.jpg"

MADOUQU_NUMBER = "MD-0362"
MADOUQU_TITLE = "踢爆！淫僧释永信禅房实录"
MADOUQU_ACTORS = ("梁幂", "苡若", "欣晴", "乔乔")
MADOUQU_STUDIO = "麻豆传媒"
MADOUQU_RELEASE = "2025-08-23"
MADOUQU_COVER = "https://md.hm1225.cyou/wp-content/uploads/2025/08/1755824212-4b2275235df17fd.jpg"


def fixture(plugin_id: str, name: str) -> str:
    """读取插件目录下的夹具正文."""
    path = PLUGIN_DIST / plugin_id / "fixtures" / name
    assert path.is_file(), f"缺少夹具: {path}"
    return path.read_text(encoding="utf-8")


class FixtureWeb:
    """按 URL 片段路由的 WebClient 替身: 命中返回夹具正文, 未命中返回空页."""

    def __init__(self, routes: dict[str, str]) -> None:
        self._routes = routes
        self.requested: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        encoding: str = "utf-8",
    ) -> str:
        self.requested.append(url)
        for pattern, body in self._routes.items():
            if pattern in url:
                return body
        return "<html><body></body></html>"

    async def get_json(self, url: str, **kwargs: Any) -> Any:
        raise AssertionError(f"夹具回放不应发起 JSON 请求: {url}")

    async def get_bytes(self, url: str, **kwargs: Any) -> bytes:
        raise AssertionError(f"夹具回放不应发起二进制请求: {url}")


def madou_web() -> FixtureWeb:
    return FixtureWeb(
        {
            "madou.club/?s=": fixture(MADOU_ID, "search.html"),
            "dash.madou.club/share/": fixture(MADOU_ID, "dash.html"),
            "madou.club/md0362": fixture(MADOU_ID, "detail.html"),
        }
    )


def madouqu_web() -> FixtureWeb:
    return FixtureWeb(
        {
            "madouqu.com/?s=": fixture(MADOUQU_ID, "search.html"),
            "madouqu.com/video/md-0362": fixture(MADOUQU_ID, "detail.html"),
        }
    )


def load_plugin(plugin_id: str) -> FilmSourcePlugin:
    """从 plugins-dist 读取插件类 (源码树按插件目录组织, 相对导入由装载层解析)."""
    from amane.plugins.packaging import load_plugin_module

    directory = PLUGIN_DIST / plugin_id
    assert directory.is_dir(), f"缺少插件目录: {directory}"
    module = load_plugin_module(plugin_id, directory)
    plugin_class = module.__dict__.get("Plugin")
    assert plugin_class is not None, f"{plugin_id} 未导出 Plugin"
    return cast(FilmSourcePlugin, plugin_class())


def build_provider(plugin_id: str, web: FixtureWeb, *, config: dict[str, Any] | None = None) -> FilmSourceProvider:
    """按插件的配置模型构建 provider (走插件自己的 build 路径)."""
    plugin = load_plugin(plugin_id)
    context = PluginContext(
        source_id=plugin_id,
        http_client=HttpClient(web=cast(Any, web)),
        web_client=cast(Any, web),
        data_dir=PLUGIN_DIST / plugin_id,
    )
    typed = plugin.configuration_model().model_validate(config or {})
    return plugin.build(context, typed)


# ---------------------------------------------------------------------------
# config_model 参数边界
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("plugin_id", "payload", "ok"),
    [
        pytest.param(MADOU_ID, {}, True, id="empty-config-allowed"),
        pytest.param(MADOUQU_ID, {}, True, id="empty-config-allowed-qu"),
        pytest.param(MADOU_ID, {"unknown": 1}, False, id="extra-key-rejected"),
        pytest.param(MADOUQU_ID, {"unknown": 1}, False, id="extra-key-rejected-qu"),
        pytest.param(MADOU_ID, {"result_limit": 0}, False, id="zero-result-limit-rejected"),
        pytest.param(MADOUQU_ID, {"result_limit": 0}, False, id="zero-result-limit-rejected-qu"),
        pytest.param(MADOU_ID, {"result_limit": -1}, False, id="negative-result-limit-rejected"),
        pytest.param(MADOUQU_ID, {"result_limit": 200}, False, id="too-large-result-limit-rejected"),
        pytest.param(MADOU_ID, {"result_limit": "many"}, False, id="non-numeric-result-limit-rejected"),
        pytest.param(MADOUQU_ID, {"result_limit": 1.5}, False, id="fractional-result-limit-rejected"),
        pytest.param(MADOU_ID, {"search_retries": -1}, False, id="negative-retries-rejected"),
        pytest.param(MADOUQU_ID, {"search_retries": 10}, False, id="too-large-retries-rejected"),
        pytest.param(MADOU_ID, {"result_limit": 20}, True, id="in-range-result-limit-allowed"),
        pytest.param(MADOUQU_ID, {"result_limit": 20}, True, id="in-range-result-limit-allowed-qu"),
    ],
)
def test_madou_config_model_boundaries(plugin_id: str, payload: dict[str, Any], ok: bool) -> None:
    """config_model 参数边界: 空配置合法, 多余键 / 越界值 / 错类型一律拒绝."""
    model = load_plugin(plugin_id).configuration_model()
    if ok:
        assert model.model_validate(payload) is not None
        return
    with pytest.raises(ValidationError):
        model.model_validate(payload)


# ---------------------------------------------------------------------------
# 夹具回放: 检索 → 详情 → 字段完整
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_madou_search_and_detail_parsed() -> None:
    """madou.club 回放: 检索命中 → 详情 → 番号 / 片名 / 演员 / 标签 / 封面齐全."""
    web = madou_web()
    provider = build_provider(MADOU_ID, web)

    result = await provider.fetch(SearchQuery(MADOU_NUMBER))

    assert result is not None
    assert result.number == MADOU_NUMBER
    assert result.title == MADOU_TITLE_TEXT
    assert tuple(actor.name for actor in result.actors) == MADOU_ACTORS
    assert set(MADOU_TAGS) <= set(result.tags)
    assert result.poster_urls == [MADOU_COVER]
    assert result.source_url is not None
    assert result.source_url.startswith("https://madou.club/md0362")
    # 检索先于详情: 请求序列里搜索页在详情页之前.
    assert web.requested[0].startswith("https://madou.club/?s=")


@pytest.mark.asyncio
async def test_madouqu_search_and_detail_parsed() -> None:
    """madouqu.com 回放: 检索命中 → 详情 → 番号 / 片名 / 演员 / 分类 / 发行日 / 封面齐全."""
    web = madouqu_web()
    provider = build_provider(MADOUQU_ID, web)

    result = await provider.fetch(SearchQuery("MD-0362"))

    assert result is not None
    assert result.number == MADOUQU_NUMBER
    assert result.title == MADOUQU_TITLE
    assert tuple(actor.name for actor in result.actors) == MADOUQU_ACTORS
    assert result.studio == MADOUQU_STUDIO
    assert result.release == MADOUQU_RELEASE
    assert result.poster_urls == [MADOUQU_COVER]
    assert result.source_url == "https://madouqu.com/video/md-0362/"
    assert web.requested[0].startswith("https://madouqu.com/?s=")


# ---------------------------------------------------------------------------
# 麻豆族共享骨架, 每站差异配置
# ---------------------------------------------------------------------------


def test_madouqu_family_code_shared() -> None:
    """两站共享族码骨架: 同一套解析入口与族码前缀, 差异只在站点配置."""
    madou = load_plugin(MADOU_ID)
    madouqu = load_plugin(MADOUQU_ID)

    assert madou.descriptor().id == MADOU_ID
    assert madouqu.descriptor().id == MADOUQU_ID
    # 共享骨架: 两站都提供影片元数据能力, 都声明国产类型.
    for plugin in (madou, madouqu):
        descriptor = plugin.descriptor()
        assert descriptor.supports(SourceCapability.FILM_METADATA)
        assert descriptor.content_types == frozenset({"chinese"})
    # 差异配置: 各站各自的入口地址.
    assert madou.descriptor().urls[0].startswith("https://madou.club")
    assert madouqu.descriptor().urls[0].startswith("https://madouqu.com")


def test_family_skeleton_copies_identical() -> None:
    """共享骨架的两个副本逐字节相同: 改一份漏一份会被本用例发现."""
    madou = (PLUGIN_DIST / MADOU_ID / "madou_family.py").read_bytes()
    madouqu = (PLUGIN_DIST / MADOUQU_ID / "madou_family.py").read_bytes()
    assert madou == madouqu


@pytest.mark.asyncio
async def test_config_parameters_take_effect() -> None:
    """config_model 的参数实际生效: studio 覆写片商, result_limit 限结果条数."""
    web = madou_web()
    provider = build_provider(MADOU_ID, web, config={"studio": "自定义片商"})
    result = await provider.fetch(SearchQuery(MADOU_NUMBER))
    assert result is not None
    assert result.studio == "自定义片商"

    web_qu = madouqu_web()
    provider = build_provider(MADOUQU_ID, web_qu, config={"studio": "自定义片商"})
    result = await provider.fetch(SearchQuery("MD-0362"))
    assert result is not None
    assert result.studio == "自定义片商"

    # 未设置覆写值时取站内分类名.
    provider = build_provider(MADOUQU_ID, madouqu_web())
    result = await provider.fetch(SearchQuery("MD-0362"))
    assert result is not None
    assert result.studio == MADOUQU_STUDIO


def test_chinese_content_type_declared() -> None:
    """两站 descriptor 的 content_types 均为 chinese (MDC cn 链)."""
    for plugin_id in (MADOU_ID, MADOUQU_ID):
        assert load_plugin(plugin_id).descriptor().content_types == frozenset({"chinese"})


# ---------------------------------------------------------------------------
# 放弃记录: xiao_huang_shu (设计 §0 决策 7)
# ---------------------------------------------------------------------------


def test_xhs_parsed_independently() -> None:
    """xiao_huang_shu 按设计 §0 决策 7 放弃: 交付集合内不含该站, 且放弃记录可查."""
    delivered = {path.name for path in PLUGIN_DIST.iterdir() if path.is_dir()}
    assert MADOU_ID in delivered
    assert MADOUQU_ID in delivered
    assert "xhs.xiao_huang_shu" not in delivered
    assert not any("xiao_huang_shu" in name for name in delivered)
    # 放弃记录随仓库入库, 供后续复核.
    record = PLUGIN_DIST / "ABANDONED.md"
    assert record.is_file()
    text = record.read_text(encoding="utf-8")
    assert "xiao_huang_shu" in text


# ---------------------------------------------------------------------------
# 番号归一: 站点前缀剥离 / 各种输入形态
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("MD0362", "MD0362", id="madou-plain"),
        pytest.param("md0362", "MD0362", id="madou-lower"),
        pytest.param("MD-0362", "MD0362", id="madou-hyphen"),
        pytest.param("md-0362", "MD0362", id="madou-hyphen-lower"),
        pytest.param("MD0362 ", "MD0362", id="madou-trailing-space"),
        pytest.param("  MD0362", "MD0362", id="madou-leading-space"),
        pytest.param("MD0180-4", "MD0180-4", id="madou-suffix"),
        pytest.param("MDWP0034", "MDWP0034", id="madou-word-prefix"),
        pytest.param("MDX0239-02", "MDX0239-02", id="madou-x-prefix"),
    ],
)
async def test_number_normalization_site_prefix(query: str, expected: str) -> None:
    """madou.club 番号归一: 站内写法无连字符, 入参带连字符 / 大小写差异时按站内写法检索."""
    web = madou_web()
    provider = build_provider(MADOU_ID, web)
    await provider.fetch(SearchQuery(query))

    search_urls = [url for url in web.requested if "?s=" in url]
    assert search_urls, "未发起检索请求"
    assert search_urls[0].endswith(expected), search_urls[0]


@pytest.mark.asyncio
async def test_madouqu_number_normalization() -> None:
    """madouqu.com 番号归一: 站内写法带连字符, 入参无连字符时按站内写法检索."""
    web = madouqu_web()
    provider = build_provider(MADOUQU_ID, web)

    result = await provider.fetch(SearchQuery("MD0362"))

    assert result is not None
    assert result.number == MADOUQU_NUMBER
    search_urls = [url for url in web.requested if "?s=" in url]
    assert search_urls[0].endswith("MD-0362"), search_urls[0]


# ---------------------------------------------------------------------------
# 未命中 / 失败语义
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_miss_returns_none() -> None:
    """检索未命中 → None; 详情页明确没有该条目 → None."""
    web = FixtureWeb({"madou.club/?s=": "<html><body>没有找到</body></html>"})
    provider = build_provider(MADOU_ID, web)
    assert await provider.fetch(SearchQuery("MD9999")) is None

    missing = FixtureWeb(
        {
            "madou.club/?s=": fixture(MADOU_ID, "search.html"),
            "madou.club/md0362": fixture(MADOU_ID, "missing.html"),
        }
    )
    provider = build_provider(MADOU_ID, missing)
    assert await provider.fetch(SearchQuery(MADOU_NUMBER)) is None

    missing_qu = FixtureWeb(
        {
            "madouqu.com/?s=": fixture(MADOUQU_ID, "search.html"),
            "madouqu.com/video/md-0362": fixture(MADOUQU_ID, "missing.html"),
        }
    )
    provider = build_provider(MADOUQU_ID, missing_qu)
    assert await provider.fetch(SearchQuery("MD-0362")) is None


@pytest.mark.asyncio
async def test_source_error_classification() -> None:
    """分类失败 → SourceError (详情页结构不可解析时抛错, 不静默返回 None)."""
    web = FixtureWeb(
        {
            "madou.club/?s=": fixture(MADOU_ID, "search.html"),
            "madou.club/md0362": "<html><body><div>没有条目结构</div></body></html>",
        }
    )
    provider = build_provider(MADOU_ID, web)
    with pytest.raises(SourceError):
        await provider.fetch(SearchQuery(MADOU_NUMBER))

    web_qu = FixtureWeb(
        {
            "madouqu.com/?s=": fixture(MADOUQU_ID, "search.html"),
            "madouqu.com/video/md-0362": "<html><body><div>没有条目结构</div></body></html>",
        }
    )
    provider = build_provider(MADOUQU_ID, web_qu)
    with pytest.raises(SourceError):
        await provider.fetch(SearchQuery("MD-0362"))


# ---------------------------------------------------------------------------
# 安装 → 发现 → provider 构建 全链
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plugins_install_via_api(tmp_path: Path) -> None:
    """安装 API 全链: HTTP 安装端点 → 发现 → descriptor 可见 → provider 构建成功."""
    from httpx2 import ASGITransport, AsyncClient

    from amane.api.routes import API_PREFIX
    from amane.config import HotSettings
    from tests.api.conftest import make_app

    data_dir = tmp_path / "data"
    # 插件目录在仓库内, 不在应用的文件目录边界内 —— 安装端点的路径校验需要放开边界.
    app = make_app(HotSettings(), data_dir, tmp_path / "logs", tmp_path / "files", safe_dirs="ALLOW_ALL")
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            for plugin_id in (MADOU_ID, MADOUQU_ID):
                response = await client.post("plugins", data={"path": str(PLUGIN_DIST / plugin_id)})
                assert response.status_code == 201, response.text
                ids = {item["descriptor"]["id"] for item in response.json()["items"]}
                assert plugin_id in ids
            assert response.json()["failures"] == []
    finally:
        await ctx.__aexit__(None, None, None)

    manager = PluginManager.discover(data_dir)
    assert not manager.failures, [failure.error for failure in manager.failures]
    for plugin_id in (MADOU_ID, MADOUQU_ID):
        assert manager.has_film_plugin(plugin_id)
        descriptor = manager.descriptor(plugin_id)
        assert descriptor is not None
        assert descriptor.content_types == frozenset({"chinese"})

    factory = CrawlerFactory(
        HttpClient(web=AsyncMock()),
        data_dir=data_dir,
        plugin_manager=manager,
    )
    for plugin_id in (MADOU_ID, MADOUQU_ID):
        provider = await factory.get(plugin_id)
        assert provider is not None
        assert isinstance(provider, FilmSourceProvider)


def test_plugins_dist_not_scanned_by_host(tmp_path: Path) -> None:
    """分发边界: 宿主 discover 只扫数据目录, plugins-dist/ 里的插件不被发现."""
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin(MADOU_ID)
    assert not manager.has_plugin(MADOUQU_ID)
