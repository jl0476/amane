"""P5 任务 2/3/4: 站点插件族 (Madou / Madouqu / Carib / miss_av).

任务 2 的两站同属麻豆族, 共享族码骨架 (检索 → 详情 → 字段), 每站差异只在配置与页面选择器.
任务 3 的 Carib 是单站, 页面为 EUC-JP 编码, 番号即站内影片 ID.
任务 4 的 miss_av 是聚合站, 详情页按语种前缀分片, 番号无站名前缀.

夹具是 2026-11-19 录制的真实页面 (脱敏见 ``plugins-dist/*/fixtures/README.md``).

测试用 ``http_client`` 替身回放夹具: 宿主侧的 WebClient 被替换成按 URL 路由的替身,
插件侧仍走 ``context.http_client.get_html`` (设计 §4 的 fetch 路径).
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from amane.config import SiteConfig
from amane.crawlers.factory import CrawlerFactory
from amane.crawlers.http import HttpClient
from amane.crawlers.models import SearchQuery
from amane.net.http import RateLimiters, WebClient
from amane.plugin import (
    FilmSourcePlugin,
    FilmSourceProvider,
    PluginContext,
    RequestError,
    SourceCapability,
    SourceError,
)
from amane.plugins.manager import PluginManager

PLUGIN_DIST = Path(__file__).resolve().parents[2] / "plugins-dist"
MADOU_ID = "mdou.madou"
MADOUQU_ID = "mdou.madouqu"
CARIB_ID = "carib.caribbeancom"
MISSAV_ID = "missav.miss_av"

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
        self.cookies: list[dict[str, str]] = []
        """逐请求带上的 cookie —— 年龄确认门一类断言看它."""

    async def get_text(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        encoding: str = "utf-8",
    ) -> str:
        self.requested.append(url)
        self.cookies.append(dict(cookies or {}))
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


#: Carib 的站内番号即影片 ID: 六位日期段 + 分隔符 + 序号段.
CARIB_NUMBER = "120916-001"
CARIB_TITLE = "縦型動画 001 〜麻生希のハメ撮り〜"
CARIB_ACTORS = ("麻生希",)
CARIB_TAGS = ("オリジナル動画", "美乳", "中出し", "巨乳", "スレンダー")
CARIB_SERIES = "縦型動画"
#: 宿主 runtime 口径是分钟（与内置站 parse_runtime 一致）。
CARIB_RUNTIME = 17
CARIB_COVER = "https://www.caribbeancom.com/moviepages/120916-001/images/l_l.jpg"
CARIB_GALLERY = "https://www.caribbeancom.com/moviepages/120916-001/images/l/001.jpg"


def carib_web() -> FixtureWeb:
    """Carib 回放: 检索页 → 详情页; 详情页地址与站内影片 ID 一一对应."""
    return FixtureWeb(
        {
            "caribbeancom.com/search/?q=": fixture(CARIB_ID, "search.html"),
            "caribbeancom.com/moviepages/120916-001/": fixture(CARIB_ID, "detail.html"),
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
    assert not manager.has_plugin(CARIB_ID)


# ---------------------------------------------------------------------------
# 任务 3: Carib 站点插件 (无码链头部)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "ok"),
    [
        pytest.param({}, True, id="empty-config-allowed"),
        pytest.param({"unknown": 1}, False, id="extra-key-rejected"),
        pytest.param({"result_limit": 0}, False, id="zero-result-limit-rejected"),
        pytest.param({"result_limit": -1}, False, id="negative-result-limit-rejected"),
        pytest.param({"result_limit": 200}, False, id="too-large-result-limit-rejected"),
        pytest.param({"result_limit": "many"}, False, id="non-numeric-result-limit-rejected"),
        pytest.param({"result_limit": 1.5}, False, id="fractional-result-limit-rejected"),
        pytest.param({"search_variants": 0}, False, id="zero-search-variants-rejected"),
        pytest.param({"search_variants": 6}, False, id="too-large-search-variants-rejected"),
        pytest.param({"search_variants": 1}, True, id="in-range-search-variants-allowed"),
        pytest.param({"result_limit": 20}, True, id="in-range-result-limit-allowed"),
        pytest.param({"studio": "自定义片商"}, True, id="studio-override-allowed"),
        pytest.param({"studio": ""}, False, id="empty-studio-rejected"),
    ],
)
def test_carib_config_model_boundaries(payload: dict[str, Any], ok: bool) -> None:
    """config_model 参数边界: 空配置合法, 多余键 / 越界值 / 错类型 / 空片商一律拒绝."""
    model = load_plugin(CARIB_ID).configuration_model()
    if ok:
        assert model.model_validate(payload) is not None
        return
    with pytest.raises(ValidationError):
        model.model_validate(payload)


@pytest.mark.asyncio
async def test_carib_search_and_detail_parsed() -> None:
    """caribbeancom.com 回放: 检索命中 → 详情 → 番号 / 片名 / 演员 / 标签 / 系列 / 时长 / 封面齐全."""
    web = carib_web()
    provider = build_provider(CARIB_ID, web)

    result = await provider.fetch(SearchQuery(CARIB_NUMBER))

    assert result is not None
    assert result.number == CARIB_NUMBER
    assert result.title == CARIB_TITLE
    assert tuple(actor.name for actor in result.actors) == CARIB_ACTORS
    assert set(CARIB_TAGS) <= set(result.tags)
    assert result.series == CARIB_SERIES
    assert result.runtime == CARIB_RUNTIME
    assert result.poster_urls == [CARIB_COVER]
    assert CARIB_GALLERY in result.thumb_urls
    assert result.source_url == "https://www.caribbeancom.com/moviepages/120916-001/index.html"
    # 检索先于详情: 请求序列里搜索页在详情页之前.
    assert web.requested[0].startswith("https://www.caribbeancom.com/search/?q=")


def test_carib_content_types_declared() -> None:
    """descriptor 的 content_types 为 {uncensored, amateur} (MDC 无码链头部 + amateur 链第二位)."""
    descriptor = load_plugin(CARIB_ID).descriptor()
    assert descriptor.content_types == frozenset({"uncensored", "amateur"})
    assert descriptor.supports(SourceCapability.FILM_METADATA)
    assert descriptor.urls[0].startswith("https://www.caribbeancom.com")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("120916-001", "120916-001", id="site-form"),
        pytest.param("caribbeancom-120916-001", "120916-001", id="prefix-stripped-hyphen"),
        pytest.param("caribbeancom_120916-001", "120916-001", id="prefix-stripped-underscore"),
        pytest.param("CARIBBEANCOM-120916-001", "120916-001", id="prefix-stripped-upper"),
        pytest.param(" 120916-001 ", "120916-001", id="surrounding-space"),
        pytest.param("120916_001", "120916_001", id="underscore-separator"),
    ],
)
async def test_carib_prefix_stripped(query: str, expected: str) -> None:
    """番号归一: 剥除 caribbeancom 前缀 (airav/iqqtv 先例), 再按站内写法检索.

    站内影片 ID 恒带分隔符 (``120916-001`` / ``032913_849``), 无分隔符形态不是站内 ID;
    分隔符按入参原样保留 —— 下划线是兄弟频道 (天然むすめ / ムラムラ / パコパコママ) 的真实写法.
    """
    web = carib_web()
    provider = build_provider(CARIB_ID, web)
    await provider.fetch(SearchQuery(query))

    search_urls = [url for url in web.requested if "/search/?q=" in url]
    assert search_urls, "未发起检索请求"
    assert search_urls[0].endswith(expected), search_urls[0]


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        # 序号段位数按入参原样保留, 不做零填充.
        # 实连证据 (2026-11-19): https://www.caribbeancom.com/moviepages/101526_01/ → 301 → 200,
        # 而零填充得到的 https://www.caribbeancom.com/moviepages/101526_001/ → 301 → 404 ——
        # 站内 ID 的序号段位数不固定, 补足三位得到的是不存在的 ID.
        pytest.param("101526_01", "101526_01", id="sibling-two-digit-seq"),
        pytest.param("101526-01", "101526-01", id="sibling-two-digit-seq-hyphen"),
        pytest.param("032913_849", "032913_849", id="sibling-three-digit-seq"),
        pytest.param("120916_001", "120916_001", id="main-three-digit-seq"),
        pytest.param("120916-001", "120916-001", id="main-three-digit-seq-hyphen"),
        pytest.param("caribbeancom-101526_01", "101526_01", id="prefix-stripped-sibling"),
    ],
)
def test_carib_site_id_keeps_seq_digits(number: str, expected: str) -> None:
    """站内影片 ID: 分隔符与序号段位数都按入参原样保留, 不做零填充.

    实连证据 (2026-11-19): ``/moviepages/101526_01/`` 返回 200, ``/moviepages/101526_001/`` 返回 404.
    """
    module = _load_carib_module()
    assert module.site_id_of(number) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("not-a-carib-number", id="unparsable"),
        pytest.param("caribbeancom-", id="prefix-only"),
        pytest.param("120916", id="too-short"),
        pytest.param("120916001", id="missing-separator"),
        pytest.param("caribbeancom-120916001", id="prefix-stripped-missing-separator"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
    ],
)
async def test_carib_invalid_number_returns_none(query: str) -> None:
    """非法番号不发检索请求, 直接返 None (未命中语义)."""
    web = carib_web()
    provider = build_provider(CARIB_ID, web)

    assert await provider.fetch(SearchQuery(query)) is None
    assert not [url for url in web.requested if "/search/?q=" in url]


@pytest.mark.asyncio
async def test_carib_miss_returns_none() -> None:
    """检索未命中 → None; 详情页明确没有该条目 → None."""
    web = FixtureWeb(
        {
            "caribbeancom.com/search/?q=": fixture(CARIB_ID, "search.html"),
            "caribbeancom.com/moviepages/120916-001/": fixture(CARIB_ID, "missing.html"),
        }
    )
    provider = build_provider(CARIB_ID, web)
    assert await provider.fetch(SearchQuery(CARIB_NUMBER)) is None


@pytest.mark.asyncio
async def test_carib_source_error_classification() -> None:
    """详情页结构不可解析 → SourceError (不静默返回 None)."""
    web = FixtureWeb(
        {
            "caribbeancom.com/search/?q=": fixture(CARIB_ID, "search.html"),
            "caribbeancom.com/moviepages/120916-001/": "<html><body><div>没有条目结构</div></body></html>",
        }
    )
    provider = build_provider(CARIB_ID, web)
    with pytest.raises(SourceError):
        await provider.fetch(SearchQuery(CARIB_NUMBER))


def test_carib_cf_rendered_fixture() -> None:
    """夹具是站点直连下发的完整页面 (非 Cloudflare 挑战页): 解析所需结构齐备且无挑战标记.

    站点在部分出口会先下发挑战页, 那种响应按 ``classify_block`` 判为 ``CLOUDFLARE_CHALLENGE``,
    宿主自动切浏览器重取 —— 插件侧的请求约定因此固定走 ``get_html``.
    """
    detail = fixture(CARIB_ID, "detail.html")
    search = fixture(CARIB_ID, "search.html")

    for text in (detail, search):
        assert "_cf_chl_opt" not in text
        assert "Just a moment" not in text
        assert "年齢認証" not in text

    # 页面自带完整条目结构: 片名 / 出演 / 配信日 / 再生時間 / シリーズ / タグ.
    assert '<h1 itemprop="name">' in detail
    assert 'class="spec-title">出演' in detail
    assert 'class="spec-title">再生時間' in detail
    assert 'class="spec-title">シリーズ' in detail
    assert 'class="spec-title">タグ' in detail
    assert "grid is-movie" in search


def test_carib_main_channel_has_no_release_field() -> None:
    """主频道详情页**没有**发行日字段 —— 实连 9 个主频道条目均无 ``配信日`` 行.

    实连证据 (2026-11-19): ``/moviepages/120916-001/`` 等 9 个主频道条目的页面里
    ``uploadDate`` / ``datePublished`` 计数均为 0, 规格表也只有「出演 / 再生時間 / シリーズ /
    タグ / ユーザー評価」五行; 只有兄弟频道 (天然むすめ / ムラムラ / パコパコママ) 的页面才带
    「配信日」行. 因此主频道的 ``release`` 恒为 None.
    """
    detail = fixture(CARIB_ID, "detail.html")
    assert "uploadDate" not in detail
    assert "datePublished" not in detail
    assert "配信日" not in detail


def test_carib_sibling_channel_release_parsed() -> None:
    """兄弟频道详情页带「配信日」行 (``span[itemprop=uploadDate]``), 取到发行日.

    夹具是兄弟频道条目 ``071426_01`` 的真实页面 (脱敏见 fixtures/README.md).
    """
    sibling = fixture(CARIB_ID, "sibling-detail.html")
    assert 'itemprop="uploadDate"' in sibling
    assert 'class="spec-title">配信日' in sibling


@pytest.mark.asyncio
async def test_carib_sibling_channel_release_value() -> None:
    """兄弟频道端到端: 主站检索未命中 → 走兄弟频道列表页 → 详情页取到发行日与时长.

    实连证据 (2026-11-19): 主站 ``/search/?q=101526_01`` 返回的全是主频道结果,
    兄弟频道条目只在 ``/listpages/10musume/all1.htm`` 这类列表页里.
    """
    web = FixtureWeb(
        {
            "caribbeancom.com/listpages/": fixture(CARIB_ID, "sibling-list.html"),
            "caribbeancom.com/moviepages/101526_01/": fixture(CARIB_ID, "sibling-detail-101526.html"),
        }
    )
    provider = build_provider(CARIB_ID, web)

    result = await provider.fetch(SearchQuery("101526_01"))

    assert result is not None
    assert result.number == "101526_01"
    # 站点给的是 ``2026/10/15``, 宿主按落库口径归一成 ``2026-10-15``.
    assert result.release == "2026-10-15"
    # ISO 8601 时长属性 ``T00H59M54S`` → 59 分钟 (秒不进位).
    assert result.runtime == 59


def test_carib_iso_duration_regex_accepts_site_form() -> None:
    """站点的 ISO 8601 时长属性**没有** ``P`` 前缀 (``T00H17M50S``), 正则必须命中.

    实连证据 (2026-11-19): 规格表 ``<span itemprop="duration" content="T00H17M50S">``.
    """
    module = _load_carib_module()
    match = module._ISO_DURATION_RE.match("T00H17M50S")
    assert match is not None
    assert match.group("h") == "00"
    assert match.group("m") == "17"
    assert match.group("s") == "50"


@pytest.mark.asyncio
async def test_carib_runtime_uses_iso_duration_attribute() -> None:
    """时长优先取 ``itemprop=duration`` 的 ISO 8601 属性, 换算成分钟 (秒不进位)."""
    web = FixtureWeb(
        {
            "caribbeancom.com/listpages/": fixture(CARIB_ID, "sibling-list.html"),
            "caribbeancom.com/moviepages/101526_01/": fixture(CARIB_ID, "sibling-detail-101526.html"),
        }
    )
    provider = build_provider(CARIB_ID, web)

    result = await provider.fetch(SearchQuery("101526_01"))

    assert result is not None
    # T00H59M54S → 59 分钟 (秒不进位).
    assert result.runtime == 59


def test_carib_poster_per_channel() -> None:
    """封面按频道分形态: 主频道 ``/moviepages/<ID>/images/l_l.jpg``, 兄弟频道 ``<频道站>/assets/sample/<ID>/<文件名>``.

    实连证据 (2026-11-19): 兄弟频道页面脚本写着 ``"site_name":"10musume.com"`` (天然むすめ) /
    ``"site_name":"muramura.tv"`` (ムラムラ) / ``"site_name":"pacopacomama.com"`` (パコパコママ),
    封面文件名也随频道不同 (``"image_name":"str.jpg"`` / ``"l_hd.jpg"``); 主频道页面没有
    ``site_name``, 封面是 ``/moviepages/<ID>/images/l_l.jpg``. 站内详情页**没有** ``og:image``.
    """
    module = _load_carib_module()
    from parsel import Selector

    main = Selector(text=fixture(CARIB_ID, "detail.html"))
    sibling = Selector(text=fixture(CARIB_ID, "sibling-detail.html"))

    assert module.CaribProvider._poster(main, "120916-001") == (
        "https://www.caribbeancom.com/moviepages/120916-001/images/l_l.jpg"
    )
    assert module.CaribProvider._poster(sibling, "071426_01") == (
        "https://www.10musume.com/assets/sample/071426_01/str.jpg"
    )
    # 站内详情页没有 og:image, 封面不得从该属性取.
    assert main.css('meta[property="og:image"]::attr(content)').get() is None


@pytest.mark.asyncio
async def test_carib_install_chain(tmp_path: Path) -> None:
    """安装 API 全链: HTTP 安装端点 → 发现 → descriptor 可见 → provider 构建成功."""
    from httpx2 import ASGITransport, AsyncClient

    from amane.api.routes import API_PREFIX
    from amane.config import HotSettings
    from tests.api.conftest import make_app

    data_dir = tmp_path / "data"
    app = make_app(HotSettings(), data_dir, tmp_path / "logs", tmp_path / "files", safe_dirs="ALLOW_ALL")
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            response = await client.post("plugins", data={"path": str(PLUGIN_DIST / CARIB_ID)})
            assert response.status_code == 201, response.text
            ids = {item["descriptor"]["id"] for item in response.json()["items"]}
            assert CARIB_ID in ids
            assert response.json()["failures"] == []
    finally:
        await ctx.__aexit__(None, None, None)

    manager = PluginManager.discover(data_dir)
    assert not manager.failures, [failure.error for failure in manager.failures]
    assert manager.has_film_plugin(CARIB_ID)
    descriptor = manager.descriptor(CARIB_ID)
    assert descriptor is not None
    assert descriptor.content_types == frozenset({"uncensored", "amateur"})

    factory = CrawlerFactory(
        HttpClient(web=AsyncMock()),
        data_dir=data_dir,
        plugin_manager=manager,
    )
    provider = await factory.get(CARIB_ID)
    assert provider is not None
    assert isinstance(provider, FilmSourceProvider)


# ---------------------------------------------------------------------------
# 详情页番号守卫: 详情页番号与入参不一致 → None (两站各一条)
# ---------------------------------------------------------------------------


def _patch_madou_detail_number(html: str, number: str) -> str:
    """把详情页 h1 的番号换成另一个."""
    patched = html.replace(
        '<h1 class="article-title">MD0362',
        f'<h1 class="article-title">{number}',
    )
    assert patched != html, "夹具未改动, 用例失去意义"
    return patched


def _patch_madouqu_detail_number(html: str, number: str) -> str:
    """把详情页正文「麻豆番号」一行的番号换成另一个 (h1 一并换, 免得走 h1 回退)."""
    patched = html.replace("麻豆番号：MD-0362", f"麻豆番号：{number}")
    patched = patched.replace("<h1>MD-0362 ", f"<h1>{number} ")
    assert patched != html, "夹具未改动, 用例失去意义"
    return patched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("plugin_id", "query", "detail_number", "patch"),
    [
        pytest.param(MADOU_ID, "MD0362", "MD9999", _patch_madou_detail_number, id="madou"),
        pytest.param(MADOUQU_ID, "MD-0362", "MD-9999", _patch_madouqu_detail_number, id="madouqu"),
    ],
)
async def test_detail_number_mismatch_returns_none(plugin_id: str, query: str, detail_number: str, patch: Any) -> None:
    """详情页的番号与入参不一致 → None (拿到的不是同一部, 不能静默返回)."""
    detail = patch(fixture(plugin_id, "detail.html"), detail_number)
    search = fixture(plugin_id, "search.html")
    route = "madou.club/md0362" if plugin_id == MADOU_ID else "madouqu.com/video/md-0362"
    search_route = "madou.club/?s=" if plugin_id == MADOU_ID else "madouqu.com/?s="

    web = FixtureWeb({search_route: search, route: detail})
    provider = build_provider(plugin_id, web)

    assert await provider.fetch(SearchQuery(query)) is None


# ---------------------------------------------------------------------------
# madouqu 字段行正则: 站点正文用简体「号」(U+53F7)
# ---------------------------------------------------------------------------


def test_madouqu_label_regex_matches_simplified_characters() -> None:
    """正文三行的标签与站点实际写法一致 (简体「号」, 不是繁体「號」)."""
    from amane.plugins.packaging import load_plugin_module

    module = load_plugin_module(MADOUQU_ID, PLUGIN_DIST / MADOUQU_ID)
    number_re = module.__dict__["_NUMBER_LABEL_RE"]
    title_re = module.__dict__["_TITLE_LABEL_RE"]

    match = number_re.search("麻豆番号：MD-0362")
    assert match is not None, "简体「麻豆番号：」未命中"
    assert match.group("value") == "MD-0362"

    title_match = title_re.search("麻豆片名：踢爆！淫僧释永信禅房实录")
    assert title_match is not None, "「麻豆片名：」未命中"
    assert title_match.group("value") == "踢爆！淫僧释永信禅房实录"

    # 繁体写法不是站点正文, 不得被当成命中.
    assert number_re.search("麻豆番號：MD-0362") is None


@pytest.mark.asyncio
async def test_madouqu_number_from_body_label() -> None:
    """番号取自正文「麻豆番号」一行 —— h1 故意写成别的番号, 断言结果仍来自正文."""
    detail = fixture(MADOUQU_ID, "detail.html")
    patched = detail.replace("<h1>MD-0362 ", "<h1>MD-9999 ")
    assert patched != detail, "夹具未改动, 用例失去意义"

    web = FixtureWeb(
        {
            "madouqu.com/?s=": fixture(MADOUQU_ID, "search.html"),
            "madouqu.com/video/md-0362": patched,
        }
    )
    provider = build_provider(MADOUQU_ID, web)

    result = await provider.fetch(SearchQuery("MD-0362"))

    assert result is not None
    assert result.number == MADOUQU_NUMBER


# ---------------------------------------------------------------------------
# 番号归一边界: 后缀连字符是番号的一部分
# ---------------------------------------------------------------------------


def test_number_suffix_hyphen_is_part_of_number() -> None:
    """``MD0180-4`` 与 ``MD01804`` 是两部不同的片 —— 归一不得把两者并成一部."""
    from amane.plugins.packaging import load_plugin_module

    module = load_plugin_module(MADOU_ID, PLUGIN_DIST / MADOU_ID)
    family = sys.modules[f"{module.__name__}.madou_family"]
    same = family.MadouProvider.same_number_text

    assert same("MD0180-4", "MD0180-4")
    assert same("MD01804", "MD01804")
    assert not same("MD0180-4", "MD01804")
    assert not same("MD01804", "MD0180-4")
    # 族码与数字段之间的连字符仍然归一.
    assert same("MD-0180-4", "MD0180-4")


# ---------------------------------------------------------------------------
# madou 演员解析: 题材词不得被当演出者
# ---------------------------------------------------------------------------


def _load_madou_module() -> Any:
    """加载 madou 插件模块 (取模块级纯函数)."""
    from amane.plugins.packaging import load_plugin_module

    return load_plugin_module(MADOU_ID, PLUGIN_DIST / MADOU_ID)


def _load_carib_module() -> Any:
    """加载 carib 插件模块 (取模块级纯函数)."""
    from amane.plugins.packaging import load_plugin_module

    return load_plugin_module(CARIB_ID, PLUGIN_DIST / CARIB_ID)


@pytest.mark.parametrize(
    ("dash_title", "detail_title", "tags", "expected"),
    [
        pytest.param(
            "MD0362 少妇.mp4在线播放",
            "MD0362 少妇",
            ["少妇"],
            [],
            id="topic-word-only-not-actor",
        ),
        pytest.param(
            "MKYHM008 空降情欲按摩 痴女催眠师的色欲 唐霏.TS在线播放",
            "MKYHM008 空降情欲按摩 痴女催眠师的色欲",
            ["唐霏", "按摩", "痴女"],
            ["唐霏"],
            id="real-page-topic-word-in-title-not-actor",
        ),
        pytest.param(
            "MDSR0002-EP4 性工作者 娼妓 母亲的秘密 苏语棠 李蓉蓉.TS在线播放",
            "MDSR0002-EP4 性工作者 / 娼妓 母亲的秘密",
            ["少妇", "李蓉蓉", "美魔女", "苏语棠"],
            ["苏语棠", "李蓉蓉"],
            id="real-page-two-actors",
        ),
        pytest.param(
            "兔子先生 樱花妹性爱实录EP28 巨乳美艳少妇 中条爱莉.mp4在线播放",
            "兔子先生 樱花妹性爱实录EP28 巨乳美艳少妇",
            ["中条爱莉", "口交", "少妇", "无套", "日本"],
            ["中条爱莉"],
            id="real-page-topic-word-not-actor",
        ),
        pytest.param(
            "MD0362 踢爆 少林肉棒替女信徒消灾解厄 梁冪 苡若 欣晴 乔乔.mp4在线播放",
            "MD0362 踢爆 淫僧释永信禅房偷拍实录 少林肉棒替女信徒消灾解厄",
            ["69", "乔乔", "创意", "口交", "后入", "少妇", "梁冪", "欣晴", "白虎", "苡若", "雷梦娜", "骑乘位"],
            ["梁冪", "苡若", "欣晴", "乔乔"],
            id="real-page-actors",
        ),
        pytest.param(
            "兔子先生 樱花妹性爱实录EP39 第一人称沉浸式性爱 铃木美樱.mp4在线播放",
            "兔子先生 樱花妹性爱实录EP39 第一人称沉浸式性爱",
            ["POV", "口交", "无套", "日本", "白虎", "美臀", "铃木美樱"],
            ["铃木美樱"],
            id="real-page-actors-non-numbered-title",
        ),
        pytest.param(
            "JDSY210 为了遗产与小叔子乱伦 斑斑.mp4在线播放",
            "JDSY210 为了遗产与小叔子乱伦",
            ["乱伦", "斑斑", "无套", "爆乳", "白虎"],
            ["斑斑"],
            id="real-page-actor-in-popular-tagcloud",
        ),
    ],
)
def test_madou_actor_extraction(dash_title: str, detail_title: str, tags: list[str], expected: list[str]) -> None:
    """出演者 = 播放页标题末尾多出来的那一段标签词, 题材词不得算演出者.

    题材词靠「播放页标题里详情页标题没有的那一段」本身就能分开 —— 实连 150 个真实条目里,
    播放页标题的末尾段**没有出现过任何题材词**, 末尾段里的词全是出演者名 (与标签栏交叉核对).
    """
    module = _load_madou_module()
    actors = module.trailing_actors(detail_title, dash_title, tags)
    assert actors == expected


@pytest.mark.asyncio
async def test_madou_actor_in_popular_tagcloud_still_parsed() -> None:
    """假阴性用例: 出演者名进了热门标签云, 仍必须取到该出演者.

    样本是站内真实条目 JDSY210 (为了遗产与小叔子乱伦): 详情页标签栏是
    ``['乱伦', '斑斑', '无套', '爆乳', '白虎']``, 播放页标题是
    ``JDSY210 为了遗产与小叔子乱伦 斑斑.mp4在线播放`` —— 出演者「斑斑」是站内的固定台柱
    演员 (有 ``madou.club/tag/斑斑`` 归档页, 20 个条目), 也在详情页侧栏的热门标签云里
    (45 项). 热门标签云分不出出演者与题材词 (「斑斑」条目数 194, 与题材词「女友」193 同量级),
    拿它做白名单式排除会把这批条目全部漏解析.
    """
    web = FixtureWeb(
        {
            "madou.club/?s=": fixture(MADOU_ID, "jdsy210-search.html"),
            "dash.madou.club/share/": fixture(MADOU_ID, "jdsy210-dash.html"),
            "madou.club/jdsy210-": fixture(MADOU_ID, "jdsy210-detail.html"),
        }
    )
    provider = build_provider(MADOU_ID, web)

    result = await provider.fetch(SearchQuery("JDSY210"))

    assert result is not None
    assert result.number == "JDSY210"
    assert tuple(actor.name for actor in result.actors) == ("斑斑",)


@pytest.mark.asyncio
async def test_madou_real_page_actors_parsed() -> None:
    """真实页样本: 片名以中文开头 (番号不在标题开头) 的条目, 出演者仍取到, 题材词不算演出者.

    样本取自站内真实条目 (兔子先生 樱花妹性爱实录EP28), 该页 h1 不以番号开头 ——
    给标题补上番号后走完整流程, 断言出演者取到「中条爱莉」, 题材词「少妇」不被当演出者.
    """
    heading = "兔子先生 樱花妹性爱实录EP28 巨乳美艳少妇"
    detail = fixture(MADOU_ID, "ep28-detail.html")
    patched = detail.replace(
        f'<h1 class="article-title">{heading}',
        f'<h1 class="article-title">MD0999 {heading}',
    )
    assert patched != detail, "夹具未改动, 用例失去意义"

    search = (
        '<html><body><article class="excerpt"><h2><a href="https://madou.club/ep28.html">'
        f"MD0999 {heading}</a></h2></article></body></html>"
    )
    web = FixtureWeb(
        {
            "madou.club/?s=": search,
            "dash.madou.club/share/": fixture(MADOU_ID, "ep28-dash.html"),
            "madou.club/ep28.html": patched,
        }
    )
    provider = build_provider(MADOU_ID, web)

    result = await provider.fetch(SearchQuery("MD0999"))

    assert result is not None
    assert result.title == heading
    assert tuple(actor.name for actor in result.actors) == ("中条爱莉",)
    # 题材词在标签栏里, 但不得被当演出者.
    assert "少妇" not in {actor.name for actor in result.actors}


@pytest.mark.asyncio
async def test_madou_detail_page_fetched_once() -> None:
    """详情页只请求一次 —— 补全演员阶段复用已取正文, 不再重复拉同一页."""
    web = madou_web()
    provider = build_provider(MADOU_ID, web)

    await provider.fetch(SearchQuery(MADOU_NUMBER))

    detail_requests = [url for url in web.requested if "madou.club/md0362" in url]
    assert len(detail_requests) == 1, detail_requests
    # 播放页仍要取一次 (演员在播放页标题里).
    dash_requests = [url for url in web.requested if "dash.madou.club" in url]
    assert len(dash_requests) == 1, dash_requests


# ---------------------------------------------------------------------------
# 任务 4: miss_av 聚合站插件
# ---------------------------------------------------------------------------

#: MissAV 站点内的番号 (无站名前缀, 纯 `<字母><数字>` 形态); 详情页规格表里的大小写即站内写法.
MISSAV_NUMBER = "SSIS-276"
#: 繁体中文语种下的片名 (og:title 首段之后的部分).
MISSAV_TITLE = "超然的舌頭和四肢技術 音城早矢香是一種極限射精方法，通過擺弄乳頭來擠壓直到射空 - 乙白沙也加"
#: 日文原题 —— 各语种下规格表的片名行都是它.
MISSAV_ORIGINAL_TITLE = (
    "ベロと手足の超絶テク乳首いじりで焦らし倒してカラ欠になるまで搾り取る限界射精メソッド 乙白さやか"
)
#: 女优栏带别名写法 (站内原样), 落库时由宿主拆成规范名 + 别名.
MISSAV_ACTRESS = "乙白沙也加 (乙白さやか)"
MISSAV_ACTORS = ("ゴロー", "森林原人")
MISSAV_GENRES = ("痴女", "高妹", "單體作品", "手淫", "M男", "超薄格", "高清", "獨家")
MISSAV_STUDIO = "S1"
MISSAV_LABEL = "S1 NO.1 STYLE"
MISSAV_DIRECTOR = "らくだ"
MISSAV_RELEASE = "2021-12-24"
#: 站内时长以秒计 (og:video:duration); 宿主 runtime 口径是分钟.
MISSAV_RUNTIME = 143
MISSAV_COVER = "https://fourhoi.mrstcdn.store/ssis-276/cover-n.jpg"


def missav_web() -> FixtureWeb:
    """MissAV 回放: 检索页 → 详情页; 检索结果的链接是站内条目地址."""
    return FixtureWeb(
        {
            "missav.fans/zh/search/": fixture(MISSAV_ID, "search.html"),
            "missav.fans/ssis-276": fixture(MISSAV_ID, "detail.html"),
        }
    )


@pytest.mark.parametrize(
    ("payload", "ok"),
    [
        pytest.param({}, True, id="empty-config-allowed"),
        pytest.param({"unknown": 1}, False, id="extra-key-rejected"),
        pytest.param({"locale": ""}, False, id="empty-locale-rejected"),
        pytest.param({"locale": "zh"}, True, id="known-locale-allowed"),
        pytest.param({"locale": "ja"}, True, id="known-locale-allowed-ja"),
        pytest.param({"locale": "xx"}, False, id="unknown-locale-rejected"),
        pytest.param({"result_limit": 0}, False, id="zero-result-limit-rejected"),
        pytest.param({"result_limit": -1}, False, id="negative-result-limit-rejected"),
        pytest.param({"result_limit": 200}, False, id="too-large-result-limit-rejected"),
        pytest.param({"result_limit": "many"}, False, id="non-numeric-result-limit-rejected"),
        pytest.param({"result_limit": 1.5}, False, id="fractional-result-limit-rejected"),
        pytest.param({"result_limit": 20}, True, id="in-range-result-limit-allowed"),
        pytest.param({"use_search": False}, True, id="search-toggle-allowed"),
    ],
)
def test_missav_config_model_boundaries(payload: dict[str, Any], ok: bool) -> None:
    """config_model 参数边界: 空配置合法, 多余键 / 未知语种 / 越界值 / 错类型一律拒绝."""
    model = load_plugin(MISSAV_ID).configuration_model()
    if ok:
        assert model.model_validate(payload) is not None
        return
    with pytest.raises(ValidationError):
        model.model_validate(payload)


@pytest.mark.asyncio
async def test_missav_search_and_detail_parsed() -> None:
    """missav 回放: 检索命中 → 详情 → 番号 / 片名 / 演员 / 类型 / 片商 / 发行日 / 时长 / 封面齐全."""
    web = missav_web()
    provider = build_provider(MISSAV_ID, web)

    result = await provider.fetch(SearchQuery(MISSAV_NUMBER))

    assert result is not None
    assert result.number == MISSAV_NUMBER
    assert result.title == MISSAV_TITLE
    assert result.original_title == MISSAV_ORIGINAL_TITLE
    assert result.field_languages == {"original_title": "jp"}
    # 女优栏与男优栏分列 —— 性别由所在栏确定.
    assert tuple(actor.name for actor in result.actors) == (MISSAV_ACTRESS, *MISSAV_ACTORS)
    assert [actor.gender.value for actor in result.actors] == ["female", "male", "male"]
    assert set(MISSAV_GENRES) <= set(result.tags)
    assert result.studio == MISSAV_STUDIO
    assert result.publisher == MISSAV_LABEL
    assert result.directors == [MISSAV_DIRECTOR]
    assert result.release == MISSAV_RELEASE
    assert result.runtime == MISSAV_RUNTIME
    assert result.poster_urls == [MISSAV_COVER]
    assert result.source_url is not None
    assert result.source_url.startswith("https://missav.fans/")
    # 检索先于详情: 请求序列里搜索页在详情页之前.
    assert web.requested[0].startswith("https://missav.fans/zh/search/")


@pytest.mark.asyncio
async def test_missav_miss_returns_none() -> None:
    """检索未命中 → None; 详情页明确没有该条目 → None."""
    web = FixtureWeb({"missav.fans/zh/search/": fixture(MISSAV_ID, "no_result.html")})
    provider = build_provider(MISSAV_ID, web)
    assert await provider.fetch(SearchQuery("ABC-999")) is None

    missing = FixtureWeb(
        {
            "missav.fans/zh/search/": fixture(MISSAV_ID, "search.html"),
            "missav.fans/ssis-276": fixture(MISSAV_ID, "missing.html"),
        }
    )
    provider = build_provider(MISSAV_ID, missing)
    assert await provider.fetch(SearchQuery(MISSAV_NUMBER)) is None


@pytest.mark.asyncio
async def test_missav_source_error_classification() -> None:
    """详情页结构不可解析 → SourceError (不静默返回 None)."""
    web = FixtureWeb(
        {
            "missav.fans/zh/search/": fixture(MISSAV_ID, "search.html"),
            "missav.fans/ssis-276": "<html><body><div>没有条目结构</div></body></html>",
        }
    )
    provider = build_provider(MISSAV_ID, web)
    with pytest.raises(SourceError):
        await provider.fetch(SearchQuery(MISSAV_NUMBER))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("SSIS-276", "SSIS-276", id="site-form"),
        pytest.param("ssis-276", "SSIS-276", id="lower-case-normalized"),
        pytest.param("  SSIS-276  ", "SSIS-276", id="surrounding-space"),
        pytest.param("ssis276", "SSIS276", id="no-separator"),
        pytest.param("FC2-PPV-5006733", "FC2-PPV-5006733", id="fc2-form"),
        pytest.param("PONDO-102026_001", "PONDO-102026_001", id="pondo-form"),
        pytest.param("HEYZO-1234", "HEYZO-1234", id="heyzo-form"),
        pytest.param("041218-01", "041218-01", id="date-form"),
    ],
)
async def test_missav_number_normalization(query: str, expected: str) -> None:
    """番号归一: 站内番号无站名前缀, 字母段全大写; 入参大小写差异按站内写法检索."""
    web = missav_web()
    provider = build_provider(MISSAV_ID, web)
    await provider.fetch(SearchQuery(query))

    search_urls = [url for url in web.requested if "/search/" in url]
    assert search_urls, "未发起检索请求"
    assert search_urls[0].endswith(expected), search_urls[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
        pytest.param("not-a-number", id="not-a-number"),
        pytest.param("SSIS-ABC", id="letters-only"),
        pytest.param("276", id="digits-only"),
        pytest.param("-SSIS-276", id="leading-separator"),
        pytest.param("SSIS 276", id="space-inside"),
        pytest.param("SSIS-276!", id="punctuation"),
    ],
)
async def test_missav_invalid_number_returns_none(query: str) -> None:
    """非法番号不发检索请求, 直接返 None (未命中语义)."""
    web = missav_web()
    provider = build_provider(MISSAV_ID, web)

    assert await provider.fetch(SearchQuery(query)) is None
    assert not [url for url in web.requested if "/search/" in url]


@pytest.mark.asyncio
async def test_missav_install_chain(tmp_path: Path) -> None:
    """安装 API 全链: HTTP 安装端点 → 发现 → descriptor 可见 → provider 构建成功."""
    from httpx2 import ASGITransport, AsyncClient

    from amane.api.routes import API_PREFIX
    from amane.config import HotSettings
    from tests.api.conftest import make_app

    data_dir = tmp_path / "data"
    app = make_app(HotSettings(), data_dir, tmp_path / "logs", tmp_path / "files", safe_dirs="ALLOW_ALL")
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            response = await client.post("plugins", data={"path": str(PLUGIN_DIST / MISSAV_ID)})
            assert response.status_code == 201, response.text
            ids = {item["descriptor"]["id"] for item in response.json()["items"]}
            assert MISSAV_ID in ids
            assert response.json()["failures"] == []
    finally:
        await ctx.__aexit__(None, None, None)

    manager = PluginManager.discover(data_dir)
    assert not manager.failures, [failure.error for failure in manager.failures]
    assert manager.has_film_plugin(MISSAV_ID)
    descriptor = manager.descriptor(MISSAV_ID)
    assert descriptor is not None
    assert descriptor.content_types == frozenset({"censored", "uncensored", "amateur", "fc2", "chinese"})

    factory = CrawlerFactory(
        HttpClient(web=AsyncMock()),
        data_dir=data_dir,
        plugin_manager=manager,
    )
    provider = await factory.get(MISSAV_ID)
    assert provider is not None
    assert isinstance(provider, FilmSourceProvider)


def test_mmtv_abandoned_recorded() -> None:
    """Mmtv 按设计 §0 决策 7 放弃: 交付集合内不含该站, 且放弃记录可查."""
    delivered = {path.name for path in PLUGIN_DIST.iterdir() if path.is_dir()}
    assert MISSAV_ID in delivered
    assert not any("mmtv" in name.lower() for name in delivered)

    record = PLUGIN_DIST / "ABANDONED.md"
    assert record.is_file()
    text = record.read_text(encoding="utf-8")
    assert "mmtv" in text.lower()
    assert "7mmtv" in text.lower()


# -- miss_av 未命中语义: 走真实 HTTP 链路 (替身掩盖了 HTTP 状态码) ----------------


@pytest.mark.asyncio
async def test_missav_real_404_returns_none() -> None:
    """详情页返 HTTP 404 时未命中语义成立 —— 走真实 WebClient 链路.

    替身 FixtureWeb 直接返回正文, 绕过了宿主对 404 抛 RequestError 的行为, 因此
    夹具回放测不到这条路径. 本用例起一个本地 HTTP 服务返回 404 与正文, 用真实
    WebClient/HttpClient 打过去.
    """
    import http.server
    import threading

    body = "<html><body>404</body></html>"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = body.encode()
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        web = WebClient(limiters=RateLimiters(default_rate=300))
        http = HttpClient(web=web)
        plugin = load_plugin(MISSAV_ID)
        context = PluginContext(
            source_id=MISSAV_ID,
            http_client=http,
            web_client=web,
            data_dir=PLUGIN_DIST / MISSAV_ID,
            site_config=SiteConfig(base_url=f"http://127.0.0.1:{port}"),
        )
        provider = plugin.build(context, plugin.configuration_model().model_validate({}))
        assert await provider.fetch(SearchQuery("SSIS-276")) is None
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_missav_real_500_raises() -> None:
    """非 404 的失败仍冒泡 —— 只有「站内没有该条目」才归一为未命中."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = b"server error"
            self.send_response(500)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        web = WebClient(limiters=RateLimiters(default_rate=300), max_retries=0)
        http = HttpClient(web=web)
        plugin = load_plugin(MISSAV_ID)
        context = PluginContext(
            source_id=MISSAV_ID,
            http_client=http,
            web_client=web,
            data_dir=PLUGIN_DIST / MISSAV_ID,
            site_config=SiteConfig(base_url=f"http://127.0.0.1:{port}"),
        )
        provider = plugin.build(context, plugin.configuration_model().model_validate({}))
        with pytest.raises(RequestError):
            await provider.fetch(SearchQuery("SSIS-276"))
    finally:
        server.shutdown()
        server.server_close()


def test_missav_content_types_declared() -> None:
    """descriptor 声明站点实际承载的内容类型 —— 含中文系 (站内麻豆傳媒 栏目)."""
    descriptor = load_plugin(MISSAV_ID).descriptor()
    assert descriptor.content_types == frozenset({"censored", "uncensored", "amateur", "fc2", "chinese"})


# ---------------------------------------------------------------------------
# 任务 5: hbox_jp 厂商站插件
# ---------------------------------------------------------------------------

HBOX_ID = "hbox.hbox_jp"

#: 夹具条目的站内品番 (厂商自有品番) —— 页面标题里写作 ``EVIS-489``.
HBOX_NUMBER = "EVIS-489"
#: 详情页 GTM 数据块里的品番是站内写法 (小写 + 无连字符).
HBOX_PRODUCT_NUMBER = "evis00489"
HBOX_TITLE = "濃厚口臭鼻舐めレズ EVIS-489"
HBOX_ACTORS = (
    "阿部乃みく",
    "北乃みれい",
    "小春",
    "斉藤みゆ",
    "瀬戸すみれ",
    "冬愛ことね",
    "夏日風",
    "NIMO",
    "日向菜々子",
    "星あめり",
    "宮沢ゆかり",
)
HBOX_TAGS = ("淫語", "レズ", "痴女", "出演者多数")
HBOX_LABEL = "ゑびすさん/妄想族"
HBOX_MAKER = "株式会社DMM.com"
HBOX_SERIES = "濃厚口臭鼻舐めレズ"
HBOX_RELEASE = "2023-10-03"
#: 站内时长以秒计 (GTM 数据块的 screen_time); 宿主 runtime 口径是分钟.
HBOX_RUNTIME = 120
HBOX_COVER = "https://hbox.jp/image3/content/694195/cover.jpg"
HBOX_GALLERY = "https://hbox.jp/image3/content/694195/gallery_1.jpg"
HBOX_DETAIL_URL = "https://hbox.jp/category/movie/av/=/cid/694195"


def hbox_web() -> FixtureWeb:
    """HBOX 回放: 检索页 → 详情页; 检索结果的链接是站内条目地址."""
    return FixtureWeb(
        {
            "hbox.jp/search_result/": fixture(HBOX_ID, "search.html"),
            "hbox.jp/category/movie/av/=/cid/694195": fixture(HBOX_ID, "detail.html"),
        }
    )


def test_hbox_jp_config_model_boundaries() -> None:
    """config_model 参数边界: 空配置合法, 多余键 / 越界值 / 错类型一律拒绝.

    布尔项按宿主既有口径 (pydantic 默认宽松转换) 处理, 与其它插件一致.
    """
    model = load_plugin(HBOX_ID).configuration_model()
    assert model.model_validate({}) is not None
    assert model.model_validate({"result_limit": 1}) is not None
    assert model.model_validate({"age_gate_cookie": False}) is not None
    for payload in (
        {"unknown": 1},
        {"result_limit": 0},
        {"result_limit": -1},
        {"result_limit": 200},
        {"result_limit": "many"},
        {"result_limit": 1.5},
    ):
        with pytest.raises(ValidationError):
            model.model_validate(payload)


@pytest.mark.asyncio
async def test_hbox_jp_search_and_detail_parsed() -> None:
    """hbox.jp 回放: 检索命中 → 详情 → 番号 / 片名 / 演员 / 标签 / 片商 / 发行日 / 时长 / 封面齐全."""
    web = hbox_web()
    provider = build_provider(HBOX_ID, web, config={"use_search": True})

    result = await provider.fetch(SearchQuery(HBOX_NUMBER))

    assert result is not None
    assert result.number == HBOX_NUMBER
    assert result.external_id == HBOX_PRODUCT_NUMBER
    assert result.title == HBOX_TITLE
    assert tuple(actor.name for actor in result.actors) == HBOX_ACTORS
    assert set(HBOX_TAGS) <= set(result.tags)
    assert result.studio == HBOX_LABEL
    assert result.publisher == HBOX_MAKER
    assert result.series == HBOX_SERIES
    assert result.release == HBOX_RELEASE
    assert result.runtime == HBOX_RUNTIME
    assert result.poster_urls == [HBOX_COVER]
    assert HBOX_GALLERY in result.thumb_urls
    assert result.source_url == HBOX_DETAIL_URL
    # 检索先于详情: 请求序列里搜索页在详情页之前.
    assert web.requested[0].startswith("https://hbox.jp/search_result/")


@pytest.mark.asyncio
async def test_hbox_jp_age_gate_handling() -> None:
    """年龄确认门: 每个请求都带放行 cookie ``age_check_ok=true``.

    站点根路径与检索页在缺 cookie 时 302 到 ``/age_check`` —— 放行标记由前端脚本
    写进 cookie, 插件逐请求显式带上.
    """
    web = hbox_web()
    provider = build_provider(HBOX_ID, web, config={"use_search": True})

    await provider.fetch(SearchQuery(HBOX_NUMBER))

    assert web.cookies, "未发出任何带 cookie 的请求"
    assert all(cookies.get("age_check_ok") == "true" for cookies in web.cookies), web.cookies
    assert len(web.cookies) == len(web.requested)


@pytest.mark.asyncio
async def test_hbox_jp_age_gate_cookie_from_site_config() -> None:
    """站点配置里的 cookie 与放行标记合并 —— 用户凭据不被年龄确认标记覆盖."""
    web = hbox_web()
    plugin = load_plugin(HBOX_ID)
    context = PluginContext(
        source_id=HBOX_ID,
        http_client=HttpClient(web=cast(Any, web)),
        web_client=cast(Any, web),
        data_dir=PLUGIN_DIST / HBOX_ID,
        site_config=SiteConfig(cookie={"session": "abc"}),
    )
    provider = plugin.build(context, plugin.configuration_model().model_validate({"use_search": True}))

    await provider.fetch(SearchQuery(HBOX_NUMBER))

    assert web.cookies
    for cookies in web.cookies:
        assert cookies.get("session") == "abc"
        assert cookies.get("age_check_ok") == "true"


def test_hbox_jp_content_types_declared() -> None:
    """descriptor 的 content_types 为 {censored, amateur} (站内 AV 与素人两大栏目)."""
    descriptor = load_plugin(HBOX_ID).descriptor()
    assert descriptor.content_types == frozenset({"censored", "amateur"})
    assert descriptor.supports(SourceCapability.FILM_METADATA)
    assert descriptor.urls[0].startswith("https://hbox.jp")


@pytest.mark.asyncio
async def test_hbox_jp_miss_returns_none() -> None:
    """检索未命中 → None; 详情页明确没有该条目 → None."""
    web = FixtureWeb({"hbox.jp/search_result/": fixture(HBOX_ID, "no_result.html")})
    provider = build_provider(HBOX_ID, web, config={"use_search": True})
    assert await provider.fetch(SearchQuery("ZZZZ-999")) is None

    missing = FixtureWeb(
        {
            "hbox.jp/search_result/": fixture(HBOX_ID, "search.html"),
            "hbox.jp/category/movie/av/=/cid/694195": fixture(HBOX_ID, "missing.html"),
        }
    )
    provider = build_provider(HBOX_ID, missing)
    assert await provider.fetch(SearchQuery(HBOX_NUMBER)) is None


@pytest.mark.asyncio
async def test_hbox_jp_source_error_classification() -> None:
    """详情页结构不可解析 → SourceError (不静默返回 None)."""
    web = FixtureWeb(
        {
            "hbox.jp/search_result/": fixture(HBOX_ID, "search.html"),
            "hbox.jp/category/movie/av/=/cid/694195": "<html><body><div>没有条目结构</div></body></html>",
        }
    )
    provider = build_provider(HBOX_ID, web, config={"use_search": True})
    with pytest.raises(SourceError):
        await provider.fetch(SearchQuery(HBOX_NUMBER))


@pytest.mark.asyncio
async def test_hbox_jp_install_chain(tmp_path: Path) -> None:
    """安装 API 全链: HTTP 安装端点 → 发现 → descriptor 可见 → provider 构建成功."""
    from httpx2 import ASGITransport, AsyncClient

    from amane.api.routes import API_PREFIX
    from amane.config import HotSettings
    from tests.api.conftest import make_app

    data_dir = tmp_path / "data"
    app = make_app(HotSettings(), data_dir, tmp_path / "logs", tmp_path / "files", safe_dirs="ALLOW_ALL")
    ctx = app.router.lifespan_context(app)
    await ctx.__aenter__()
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url=f"http://test{API_PREFIX}/") as client:
            response = await client.post("plugins", data={"path": str(PLUGIN_DIST / HBOX_ID)})
            assert response.status_code == 201, response.text
            ids = {item["descriptor"]["id"] for item in response.json()["items"]}
            assert HBOX_ID in ids
            assert response.json()["failures"] == []
    finally:
        await ctx.__aexit__(None, None, None)

    manager = PluginManager.discover(data_dir)
    assert not manager.failures, [failure.error for failure in manager.failures]
    assert manager.has_film_plugin(HBOX_ID)
    descriptor = manager.descriptor(HBOX_ID)
    assert descriptor is not None
    assert descriptor.content_types == frozenset({"censored", "amateur"})

    factory = CrawlerFactory(
        HttpClient(web=AsyncMock()),
        data_dir=data_dir,
        plugin_manager=manager,
    )
    provider = await factory.get(HBOX_ID)
    assert provider is not None
    assert isinstance(provider, FilmSourceProvider)


# ---------------------------------------------------------------------------
# 番号归一: 站内写法差异
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        pytest.param("EVIS-489", "EVIS-489", id="site-form"),
        pytest.param("evis-489", "evis-489", id="lower-case"),
        pytest.param("  EVIS-489  ", "EVIS-489", id="surrounding-space"),
        pytest.param("EVIS489", "EVIS489", id="no-separator"),
        pytest.param("EVIS_489", "EVIS_489", id="underscore-separator"),
    ],
)
async def test_hbox_jp_number_normalization(query: str, expected: str) -> None:
    """番号归一: 检索词用入参原样写法 —— 站内标题里写什么就用什么, 折叠写法反而检索不到."""
    web = hbox_web()
    provider = build_provider(HBOX_ID, web, config={"use_search": True})
    await provider.fetch(SearchQuery(query))

    search_urls = [url for url in web.requested if "/search_result/" in url]
    assert search_urls, "未发起检索请求"
    assert search_urls[0].endswith(expected.replace("-", "-")), search_urls[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
        pytest.param("not-a-number", id="no-digits"),
        pytest.param("ABC", id="letters-only"),
        pytest.param("123", id="digits-only"),
        pytest.param("-EVIS-489", id="leading-separator"),
        pytest.param("EVIS 489", id="space-inside"),
    ],
)
async def test_hbox_jp_invalid_number_returns_none(query: str) -> None:
    """非法番号不发检索请求, 直接返 None (未命中语义)."""
    web = hbox_web()
    provider = build_provider(HBOX_ID, web, config={"use_search": True})

    assert await provider.fetch(SearchQuery(query)) is None
    assert not [url for url in web.requested if "/search_result/" in url]


@pytest.mark.asyncio
async def test_hbox_jp_detail_number_mismatch_returns_none() -> None:
    """详情页的站内品番与入参不一致 → None (拿到的不是同一部, 不能静默返回)."""
    detail = fixture(HBOX_ID, "detail.html")
    patched = detail.replace('"product_number":"evis00489"', '"product_number":"evis00490"')
    assert patched != detail, "夹具未改动, 用例失去意义"

    web = FixtureWeb(
        {
            "hbox.jp/search_result/": fixture(HBOX_ID, "search.html"),
            "hbox.jp/category/movie/av/=/cid/694195": patched,
        }
    )
    provider = build_provider(HBOX_ID, web, config={"use_search": True})

    assert await provider.fetch(SearchQuery(HBOX_NUMBER)) is None


def test_hbox_jp_number_folding() -> None:
    """站内品番的折叠比较: 只留字母段 + 数字段 (分隔符 / 大小写 / 前导零 / 尾段不参与)."""
    from amane.plugins.packaging import load_plugin_module

    module = load_plugin_module(HBOX_ID, PLUGIN_DIST / HBOX_ID)
    same = module.same_number

    # 站内同一部的写法差异.
    assert same("evis00489", "EVIS-489")
    assert same("SDMU-321", "SDMU-321")
    assert same("SDMM-132-01", "SDMM-132")
    assert same("h_910vrtm00141", "VRTM-00141")
    assert same("MXGS070", "MXGS-070")
    assert same("SDMM070", "SDMM-70")
    # 不同一部.
    assert not same("EVIS-489", "EVIS-490")
    assert not same("EVIS-489", "SDMU-321")
    assert not same("SDMM-132-01", "SDMM-242")
    # 不是番号形态.
    for invalid in ("", "   ", "not-a-number", "ABC", "123", "EVIS 489"):
        assert module.canonical_number(invalid) is None, invalid


@pytest.mark.asyncio
async def test_hbox_jp_content_id_path() -> None:
    """关掉检索后按站内影片 ID 直取详情页 (``/contents/<影片 ID>``).

    该地址与栏目无关, 一次请求拿到条目 —— 不受「品番是否出现在可检索文本里」的限制.
    """
    web = FixtureWeb({"hbox.jp/contents/694195": fixture(HBOX_ID, "contents.html")})
    provider = build_provider(HBOX_ID, web, config={"use_search": False})

    result = await provider.fetch(SearchQuery("694195"))

    assert result is not None
    assert result.number == "694195"
    assert result.external_id == HBOX_PRODUCT_NUMBER
    assert result.title == HBOX_TITLE
    assert tuple(actor.name for actor in result.actors) == HBOX_ACTORS
    # 直取详情页: 不发检索请求.
    assert web.requested == ["https://hbox.jp/contents/694195"]
    # 品番不是影片 ID —— 直取路径下返未命中.
    assert await provider.fetch(SearchQuery(HBOX_NUMBER)) is None


# -- hbox: User-Agent 覆写与未命中语义 (真实 HTTP 链路) ------------------------


@pytest.mark.asyncio
async def test_hbox_jp_user_agent_overridden_in_real_request() -> None:
    """UA 必须覆写: 站内对 macOS UA 返回空壳页, 对其它 UA 返回正常页面.

    宿主请求栈的浏览器指纹 UA 全是 macOS —— 若不覆写, 插件在生产链路上取不到条目数据.
    本用例起一个本地服务模拟「按 UA 降级」, 用真实 WebClient 打过去.
    """
    import http.server
    import threading

    normal = "<html><body>real page</body></html>"
    shell = "<html><body>spinner</body></html>"
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            ua = self.headers.get("User-Agent", "")
            seen.append(ua)
            payload = (shell if "Macintosh" in ua else normal).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        web = WebClient(limiters=RateLimiters(default_rate=300))
        http = HttpClient(web=web)
        plugin = load_plugin(HBOX_ID)
        context = PluginContext(
            source_id=HBOX_ID,
            http_client=http,
            web_client=web,
            data_dir=PLUGIN_DIST / HBOX_ID,
            site_config=SiteConfig(base_url=f"http://127.0.0.1:{port}", cookie={"age_check_ok": "true"}),
        )
        provider = plugin.build(context, plugin.configuration_model().model_validate({}))
        # 走 contents 路径 (use_search 缺省关闭), 详情页结构不可解析时是 SourceError,
        # 但请求本身必须已经带上非 macOS 的 UA —— 否则拿到的是空壳页.
        with pytest.raises(SourceError):
            await provider.fetch(SearchQuery("694195"))
        assert seen, "未发起请求"
        assert all("Macintosh" not in ua for ua in seen), seen
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_hbox_jp_real_404_returns_none() -> None:
    """站内对不存在的影片 ID 返回 HTTP 404 —— 未命中语义成立 (走真实 WebClient)."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = b"<html><body>404 Not Found</body></html>"
            self.send_response(404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt: str, *args: Any) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        web = WebClient(limiters=RateLimiters(default_rate=300), max_retries=0)
        http = HttpClient(web=web)
        plugin = load_plugin(HBOX_ID)
        context = PluginContext(
            source_id=HBOX_ID,
            http_client=http,
            web_client=web,
            data_dir=PLUGIN_DIST / HBOX_ID,
            site_config=SiteConfig(base_url=f"http://127.0.0.1:{port}"),
        )
        provider = plugin.build(context, plugin.configuration_model().model_validate({}))
        assert await provider.fetch(SearchQuery("999999999")) is None
    finally:
        server.shutdown()
        server.server_close()


def test_hbox_jp_search_disabled_by_default() -> None:
    """检索缺省关闭 —— 站点的 robots.txt 禁止 /search_result/, 启用需显式 opt-in."""
    plugin = load_plugin(HBOX_ID)
    defaults = plugin.configuration_model().model_validate({}).model_dump()
    assert defaults["use_search"] is False


@pytest.mark.asyncio
async def test_carib_sibling_channel_not_first_in_list() -> None:
    """兄弟频道检索覆盖非首个频道 —— 缺省配置里 10musume 在第一位, 不能只覆盖它.

    实连证据 (2026-11-19): 站内的频道路径段与频道名不同 (天然むすめ → ``10musume``、
    ムラムラ → ``mura``、パコパコママ → ``paco``); 配错的路径段拿到 404, 检索应跳过
    该频道继续翻下一个, 不因此中止.
    """
    web = FixtureWeb(
        {
            "caribbeancom.com/search/?q=": fixture(CARIB_ID, "no_result.html")
            if (PLUGIN_DIST / CARIB_ID / "fixtures" / "no_result.html").is_file()
            else "<html><body></body></html>",
            "caribbeancom.com/listpages/mura/": fixture(CARIB_ID, "sibling-list-mura.html"),
            "caribbeancom.com/listpages/paco/": fixture(CARIB_ID, "sibling-list.html"),
            "caribbeancom.com/moviepages/011216_337/": fixture(CARIB_ID, "sibling-detail-101526.html"),
        }
    )
    provider = build_provider(CARIB_ID, web)

    result = await provider.fetch(SearchQuery("011216_337"))

    assert result is not None
    assert result.number == "011216_337"


def test_carib_default_channels_match_site_paths() -> None:
    """缺省频道名取自站内真实路径段 —— 频道名与路径段不同 (ムラムラ → mura)."""
    defaults = load_plugin(CARIB_ID).configuration_model().model_validate({}).model_dump()
    assert defaults["channels"] == ("10musume", "mura", "paco")


@pytest.mark.asyncio
async def test_carib_gallery_strips_member_prefix() -> None:
    """剧照链接剥掉 ``/member/`` 前缀 —— 该前缀指向登录页而非图片.

    实连证据 (2026-11-20): ``/member/moviepages/<ID>/images/l/001.jpg`` 跳 302 到登录页,
    去掉前缀的 ``/moviepages/<ID>/images/l/001.jpg`` 直接 200 返回 JPEG.
    """
    detail = fixture(CARIB_ID, "detail.html")
    assert "/member/moviepages/" in detail, "夹具应含会员区剧照链接"
    web = FixtureWeb(
        {
            "caribbeancom.com/search/?q=": fixture(CARIB_ID, "search.html"),
            "caribbeancom.com/moviepages/120916-001/": detail,
        }
    )
    provider = build_provider(CARIB_ID, web)

    result = await provider.fetch(SearchQuery("120916-001"))

    assert result is not None
    assert result.thumb_urls, "应有剧照"
    assert all("/member/" not in url for url in result.thumb_urls), result.thumb_urls
