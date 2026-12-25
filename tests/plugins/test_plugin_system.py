"""Film source plugin API and runtime catalog tests."""

import logging
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from structlog.testing import capture_logs

from amane.aggregate import build_graph, compile_priority
from amane.app.runtime import build_network_stack
from amane.config import HotSettings, PluginConfig, SiteConfig
from amane.crawlers.factory import CrawlerFactory
from amane.crawlers.http import HttpClient
from amane.crawlers.models import FetchOptions, MediaMetadata, SearchQuery
from amane.crawlers.site_roles import ACTOR_IMAGE_SITES, ACTOR_PROFILE_SITES
from amane.crawlers.sites.javdb import JavDBCrawler
from amane.enums import ActorGender, BrowserBackendName, BrowserMode, MetadataField
from amane.parsing import ContentType
from amane.playback import PlaybackFactory
from amane.plugin import (
    ActorMetadata,
    ActorSourcePlugin,
    ActorSourceProvider,
    ExtensionDescriptor,
    ExtensionKind,
    FaceDetectorExtension,
    FaceDetectorProvider,
    FilmSourcePlugin,
    FilmSourceProvider,
    OrganizeStrategyExtension,
    OrganizeStrategyProvider,
    PlaybackOffer,
    PlaybackPlugin,
    PlaybackProvider,
    PlaybackQuery,
    PluginContext,
    PosterSourcePlugin,
    PosterSourceProvider,
    SourceCapability,
    SourceDescriptor,
    SourceTrait,
    is_external_source_id,
    validate_external_source_id,
)
from amane.plugins.manager import PluginManager
from amane.plugins.packaging import PLUGIN_ENTRY, sources_root


def write_plugin(
    data_dir: Path,
    plugin_id: str,
    *,
    body: str | None = None,
    directory_name: str | None = None,
    api_version: str | None = None,
) -> Path:
    """Write ``plugin.py`` under ``plugins/sources/<directory_name>/``."""
    folder = directory_name or plugin_id
    plugin_dir = sources_root(data_dir) / folder
    plugin_dir.mkdir(parents=True, exist_ok=True)
    source = body if body is not None else plugin_source(plugin_id, api_version=api_version)
    (plugin_dir / PLUGIN_ENTRY).write_text(source, encoding="utf-8")
    return plugin_dir


def plugin_source(
    plugin_id: str,
    *,
    class_name: str = "Plugin",
    api_version: str | None = None,
    content_types: str = '{"censored"}',
    traits: str | None = None,
) -> str:
    version_arg = f", api_version={api_version!r}" if api_version is not None else ""
    traits_arg = f", traits=frozenset({{{traits}}})" if traits is not None else ""
    return f"""
from pydantic import BaseModel, ConfigDict

from amane.plugin import (
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SourceCapability,
    SourceDescriptor
)


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = "https://plugin.example.test"


class _Provider(FilmSourceProvider):
    async def fetch(self, query: SearchQuery, options=None) -> MediaMetadata:
        return MediaMetadata(number=query.number, title="Plugin result")


class {class_name}(FilmSourcePlugin):
    config_model = _Config

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id={plugin_id!r},
            name="Fake plugin",
            version="0.1.0",
            capabilities=frozenset({{SourceCapability.FILM_METADATA}}),
            content_types=frozenset({content_types}),
            urls=("https://plugin.example.test",){version_arg}{traits_arg},
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return _Provider()
"""


class FakePluginConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    endpoint: str = "https://plugin.example.test"


class FakeProvider(FilmSourceProvider):
    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata:
        return MediaMetadata(number=query.number, title="Plugin result")


class FakePlugin(FilmSourcePlugin):
    config_model = FakePluginConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.fake",
            name="Fake plugin",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored"}),
            urls=("https://plugin.example.test",),
            traits=frozenset({"multi_language"}),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        assert context.source_id == "acme.fake"
        assert context.data_dir.name == "acme.fake"
        assert context.data_dir.parent.name == "plugins"
        assert context.data_dir.is_dir()
        assert isinstance(config, FakePluginConfig)
        return FakeProvider()


class _FakeHttp:
    web_client = object()

    def for_source(self, source: str, config: SiteConfig | None) -> _FakeHttp:
        """镜像 ``HttpClient.for_source`` 契约 (无配置返回原对象): 工厂构建插件 context 时调用."""
        return self


def plugin_manager() -> PluginManager:
    return PluginManager({"acme.fake": FakePlugin()}, [])


def schema_enum(schema: dict[str, object], *path: str) -> list[object]:
    """从 augment 后的 schema 按 ``$defs`` 下的路径取 enum 列表, 逐级要求是 dict."""
    node: object = schema.get("$defs")
    for key in path:
        assert isinstance(node, dict), path
        node = node[key]
    assert isinstance(node, dict)
    enum = node.get("enum")
    assert isinstance(enum, list)
    return enum


def test_plugin_manager_discovers_dropins(tmp_path: Path) -> None:
    write_plugin(tmp_path, "acme.fake")
    write_plugin(tmp_path, "acme.broken", body="class Plugin:\n    pass\n")
    write_plugin(tmp_path, "acme.old", api_version="0")
    write_plugin(tmp_path, "fakesource", directory_name="fakesource")
    write_plugin(tmp_path, "plugin.squat", directory_name="plugin.squat")

    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.fake")
    origin = manager.origin("acme.fake")
    assert origin is not None
    assert origin.plugin_id == "acme.fake"
    assert Path(origin.path).name == "acme.fake"
    names = {failure.name for failure in manager.failures}
    assert names == {"acme.broken", "acme.old", "fakesource", "plugin.squat"}
    assert any("plugin subclass named Plugin" in failure.error for failure in manager.failures)
    assert any("unsupported plugin API version" in failure.error for failure in manager.failures)
    assert any("namespace.local" in failure.error for failure in manager.failures)
    assert any("reserved" in failure.error for failure in manager.failures)


def test_unknown_trait_does_not_fail_load(tmp_path: Path) -> None:
    """未知 trait 只记 warning 并忽略, 插件仍加载 — 宿主与插件版本可以不一致."""
    write_plugin(tmp_path, "acme.future", body=plugin_source("acme.future", traits='"not_a_trait"'))
    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.future")
    assert not manager.failures


def test_discover_rejects_descriptor_id_mismatch(tmp_path: Path) -> None:
    write_plugin(tmp_path, "acme.fake", directory_name="acme.other")
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.fake")
    assert not manager.has_plugin("acme.other")
    assert any("does not match directory name" in failure.error for failure in manager.failures)


def test_source_descriptor_rejects_unstable_ids() -> None:
    with pytest.raises(ValidationError, match="source id"):
        SourceDescriptor(id="FakePlugin", name="Invalid")


def test_builtin_descriptor_mirrors_profile_facts() -> None:
    """内置来源的声明经 descriptor 镜像: 引擎只读目录, 不按来源种类区分."""
    manager = PluginManager({}, [])
    official = manager.descriptor("official")
    javdb = manager.descriptor("javdb")
    theporndb = manager.descriptor("theporndb")
    assert official is not None
    assert javdb is not None
    assert theporndb is not None
    assert SourceTrait.NEEDS_PARTIAL in official.traits
    assert javdb.traits == frozenset()
    assert SourceTrait.USES_FILE_HASH in theporndb.traits


class TraitPlugin(FakePlugin):
    """在 descriptor 里声明 NEEDS_PARTIAL 的外部插件."""

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return super().descriptor().model_copy(update={"traits": frozenset({"needs_partial"})})


def test_descriptor_trait_covers_external_plugin() -> None:
    """外部插件声明的 trait 与内置来源进入同一份目录."""
    manager = PluginManager({"acme.fake": TraitPlugin()}, [])
    plugin = manager.descriptor("acme.fake")
    official = manager.descriptor("official")
    assert plugin is not None
    assert official is not None
    assert SourceTrait.NEEDS_PARTIAL in plugin.traits
    assert SourceTrait.NEEDS_PARTIAL in official.traits


@pytest.mark.parametrize(
    ("source_id", "ok"),
    [
        pytest.param("acme.fake", True, id="namespaced"),
        pytest.param("acme.foo.bar", True, id="nested-local"),
        pytest.param("javdb", False, id="builtin-single-segment"),
        pytest.param("fakesource", False, id="unnamespaced"),
        pytest.param("plugin.fake", False, id="reserved-plugin"),
        pytest.param("amane.foo", False, id="reserved-amane"),
        pytest.param("javdb.mirror", False, id="builtin-as-namespace"),
        pytest.param("acme.", False, id="empty-local"),
        pytest.param(".fake", False, id="empty-namespace"),
    ],
)
def test_external_source_id_rules(source_id: str, ok: bool) -> None:
    assert is_external_source_id(source_id) is ok
    if ok:
        assert validate_external_source_id(source_id) == source_id
        return
    with pytest.raises(ValueError):
        validate_external_source_id(source_id)


@pytest.mark.parametrize(
    ("payload", "require_available", "error"),
    [
        pytest.param(
            {
                "scraping": {"content_routes": {"censored": ["acme.fake"]}},
                "plugins": {"acme.fake": {"enabled": False}},
            },
            True,
            None,
            id="disabled-plugin-may-stay-in-route",
        ),
        pytest.param(
            {
                "scraping": {"field_priority": {"title": ["acme.fake"]}},
                "plugins": {"acme.fake": {"enabled": False}},
            },
            True,
            None,
            id="disabled-plugin-may-stay-in-field-priority",
        ),
        pytest.param(
            {
                "scraping": {"field_blacklist": {"title": ["acme.fake"]}},
                "plugins": {"acme.fake": {"enabled": False}},
            },
            True,
            None,
            id="disabled-plugin-may-stay-in-field-blacklist",
        ),
        pytest.param(
            {"plugins": {"acme.fake": {"enabled": False, "config": {"unknown": True}}}},
            True,
            None,
            id="disabled-plugin-skips-config-validation",
        ),
        pytest.param(
            {"scraping": {"content_routes": {"censored": ["acme.gone"]}}},
            False,
            None,
            id="missing-plugin-allowed-when-optional",
        ),
        pytest.param(
            {"scraping": {"content_routes": {"censored": ["acme.gone"]}}},
            True,
            "unavailable source",
            id="missing-plugin-rejected-when-required",
        ),
        pytest.param(
            {"scraping": {"content_routes": {"fc2": ["acme.fake"]}}},
            True,
            "does not support content type",
            id="content-type-mismatch",
        ),
        pytest.param(
            {"plugins": {"javdb": {"enabled": True}}},
            True,
            "namespaced source id",
            id="plugin-key-must-be-namespaced",
        ),
        pytest.param(
            {"plugins": {"plugin.foo": {"enabled": True}}},
            True,
            "namespaced source id",
            id="plugin-prefix-is-reserved-namespace",
        ),
        pytest.param(
            {"plugins": {"acme.gone": {"enabled": True}}},
            True,
            "unavailable plugin",
            id="config-for-missing-plugin-rejected-when-required",
        ),
        pytest.param(
            {"plugins": {"acme.gone": {"enabled": True}}},
            False,
            None,
            id="config-for-missing-plugin-allowed-when-optional",
        ),
        pytest.param(
            {
                "scraping": {"field_priority": {"title": ["acme.gone"]}},
            },
            False,
            None,
            id="missing-plugin-in-field-priority-optional",
        ),
        pytest.param(
            {
                "scraping": {"field_priority": {"title": ["acme.gone"]}},
            },
            True,
            "unavailable source",
            id="missing-plugin-in-field-priority-required",
        ),
        pytest.param(
            {
                "scraping": {"field_blacklist": {"title": ["acme.gone"]}},
            },
            False,
            None,
            id="missing-plugin-in-field-blacklist-optional",
        ),
        pytest.param(
            {
                "scraping": {"field_blacklist": {"title": ["acme.gone"]}},
            },
            True,
            "unavailable source",
            id="missing-plugin-in-field-blacklist-required",
        ),
    ],
)
def test_validate_hot_settings(payload: dict[str, object], require_available: bool, error: str | None) -> None:
    hot = HotSettings.model_validate(payload)
    if error is None:
        plugin_manager().validate_hot_settings(hot, require_available=require_available)
        return
    with pytest.raises(ValueError, match=error):
        plugin_manager().validate_hot_settings(hot, require_available=require_available)


def test_validate_hot_settings_rejects_invalid_plugin_config() -> None:
    hot = HotSettings.model_validate({"plugins": {"acme.fake": {"config": {"unknown": True}}}})
    with pytest.raises(ValidationError):
        plugin_manager().validate_hot_settings(hot)


def test_plugin_manager_validates_routes_config_and_schema() -> None:
    manager = plugin_manager()
    hot = HotSettings.model_validate(
        {
            "scraping": {"content_routes": {"censored": ["acme.fake"]}},
            "plugins": {"acme.fake": {"config": {"endpoint": "https://configured.test"}}},
        }
    )

    manager.validate_hot_settings(hot)
    schema = manager.plugin_config_schema("acme.fake")
    properties = schema.get("properties")
    assert isinstance(properties, dict)
    endpoint = properties.get("endpoint")
    assert isinstance(endpoint, dict)
    assert endpoint.get("default") == "https://plugin.example.test"


def test_plugin_manager_augments_route_schema() -> None:
    manager = plugin_manager()
    schema = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    defs = schema.get("$defs")
    assert isinstance(defs, dict)
    scraping = defs.get("ScrapingConfig")
    assert isinstance(scraping, dict)
    properties = scraping.get("properties")
    assert isinstance(properties, dict)
    content_routes = properties.get("content_routes")
    assert isinstance(content_routes, dict)
    additional = content_routes.get("additionalProperties")
    assert isinstance(additional, dict)
    items = additional.get("items")
    assert isinstance(items, dict)
    enum = items.get("enum")
    assert isinstance(enum, list)
    assert "acme.fake" in enum
    for field_name in ("field_priority", "field_blacklist"):
        field = properties.get(field_name)
        assert isinstance(field, dict)
        additional = field.get("additionalProperties")
        assert isinstance(additional, dict)
        items = additional.get("items")
        assert isinstance(items, dict)
        field_enum = items.get("enum")
        assert isinstance(field_enum, list)
        assert "acme.fake" in field_enum
    properties = schema.get("properties")
    assert isinstance(properties, dict)
    plugins = properties.get("plugins")
    assert isinstance(plugins, dict)
    assert plugins.get("x-hidden") is True


@pytest.mark.asyncio
async def test_factory_builds_and_caches_plugin_provider(tmp_path: Path) -> None:
    manager = plugin_manager()
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.fake": PluginConfig(config={"endpoint": "https://configured.test"})},
    )

    first = await factory.get("acme.fake")
    second = await factory.get("acme.fake")
    assert first is second
    assert first is not None
    result = await first.fetch(SearchQuery("TEST-001"))
    assert result is not None
    assert result.title == "Plugin result"

    crawlers = await factory.get_crawlers(["acme.fake"])
    assert crawlers["acme.fake"] is first


@pytest.mark.asyncio
async def test_disabled_plugin_is_not_available(tmp_path: Path) -> None:
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=plugin_manager(),
        plugin_configs={"acme.fake": PluginConfig(enabled=False)},
    )
    assert await factory.get("acme.fake") is None


def playback_plugin_source(plugin_id: str, *, capabilities: str | None = "playback") -> str:
    if capabilities is None:
        caps_arg = ""
    elif capabilities == "both":
        caps_arg = "capabilities=frozenset({SourceCapability.FILM_METADATA, SourceCapability.PLAYBACK}),"
    else:
        caps_arg = "capabilities=frozenset({SourceCapability.PLAYBACK}),"
    return f"""
import asyncio
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from amane.plugin import (
    FailureReason,
    FilePlaybackTarget,
    HlsPlaybackTarget,
    PlaybackOffer,
    PlaybackPlugin,
    PlaybackProvider,
    PlaybackQuery,
    PluginContext,
    RelativeHlsLocator,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    UpstreamPlaybackTarget,
)


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    behavior: str = "upstream"
    url: str = "http://127.0.0.1:9/"
    headers: dict[str, str] = Field(default_factory=dict)
    playlist: str | None = None
    file_path: str | None = None


KEY_FILE = "selected-key.txt"
KNOWN_KEYS = frozenset({"first", "second"})


class _Provider(PlaybackProvider):
    def __init__(self, config: _Config, data_dir: Path) -> None:
        self._config = config
        self._data_dir = data_dir

    def _record_key(self, query: PlaybackQuery) -> None:
        # 把宿主送来的选中项落到插件自己的运行数据目录, 供集成断言使用.
        (self._data_dir / KEY_FILE).write_text(query.selected_key or "-", encoding="utf-8")

    async def probe(self, query: PlaybackQuery) -> tuple[PlaybackOffer, ...]:
        if self._config.behavior == "none":
            return ()
        if self._config.behavior == "slow":
            await asyncio.sleep(3600)
        if self._config.behavior == "denied":
            raise SourceError(FailureReason.NO_USABLE_METADATA, detail="该条目索引的文件不存在: gone.mp4")
        if self._config.behavior == "error":
            raise SourceError(FailureReason.NETWORK, detail="播放来源失败")
        if self._config.behavior == "timeout":
            raise SourceError(FailureReason.TIMEOUT, detail="播放来源探测超时")
        if self._config.behavior in {"hls", "hls-offer"}:
            return (
                PlaybackOffer(
                    key="main",
                    name="Remote",
                    content_type="application/vnd.apple.mpegurl",
                    seekable=False,
                ),
            )
        if self._config.behavior == "multi":
            return (
                PlaybackOffer(key="first", name="First", content_type="video/mp4"),
                PlaybackOffer(key="second", name="Second", content_type="video/mp4"),
                PlaybackOffer(
                    key="broken",
                    name="Broken",
                    content_type="video/mp4",
                    unavailable="该条目索引的文件为空: broken.mp4",
                ),
                # 重复 key 是插件侧缺陷: 宿主丢弃后一条并记日志.
                PlaybackOffer(key="second", name="Duplicate", content_type="video/mp4"),
            )
        return (PlaybackOffer(key="main", name="Remote", content_type="video/mp4", seekable=True),)

    async def resolve(self, query: PlaybackQuery):
        if self._config.behavior == "multi":
            # 按选中项定位: 认不出来的 key 一律拒绝, 不允许静默换成另一条流.
            self._record_key(query)
            if query.selected_key is not None and query.selected_key not in KNOWN_KEYS:
                raise SourceError(FailureReason.NO_USABLE_METADATA, detail="所选文件不在该条目的索引中")
            return UpstreamPlaybackTarget(url=self._config.url, content_type="video/mp4")
        if self._config.behavior == "none":
            return None
        if self._config.behavior == "denied":
            raise SourceError(FailureReason.NO_USABLE_METADATA, detail="该条目索引的文件不存在: gone.mp4")
        if self._config.behavior == "error":
            raise SourceError(FailureReason.NETWORK, detail="播放来源失败")
        if self._config.behavior == "hls":
            return HlsPlaybackTarget(
                locator=RelativeHlsLocator(
                    self._config.url,
                    headers=self._config.headers,
                    playlist_text=self._config.playlist,
                )
            )
        if self._config.behavior == "file":
            path = self._config.file_path or (query.files[0].path if query.files else None)
            if path is None:
                return None
            return FilePlaybackTarget(path=path, content_type="video/mp4")
        return UpstreamPlaybackTarget(
            url=self._config.url,
            headers=self._config.headers,
            content_type="video/mp4",
        )

    async def subtitle(self, query: PlaybackQuery, track_id: str):
        if track_id == "vtt":
            return "WEBVTT\\n\\n00:00:00.000 --> 00:00:01.000\\nHi\\n"
        if track_id == "remote":
            return UpstreamPlaybackTarget(
                url=self._config.url,
                headers=self._config.headers,
                content_type="text/vtt",
            )
        return None


class Plugin(PlaybackPlugin):
    config_model = _Config

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id={plugin_id!r},
            name="Fake playback",
            version="0.1.0",
            {caps_arg}
            urls=("https://play.example.test",),
        )

    def build_playback(self, context: PluginContext, config: BaseModel) -> PlaybackProvider:
        assert isinstance(config, _Config)
        return _Provider(config, context.data_dir)
"""


class FakePlaybackPlugin(PlaybackPlugin):
    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.play",
            name="Fake playback",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.PLAYBACK}),
            urls=("https://play.example.test",),
        )

    def build_playback(self, context: PluginContext, config: BaseModel) -> PlaybackProvider:
        raise NotImplementedError


def test_discover_accepts_playback_only_plugin(tmp_path: Path) -> None:
    write_plugin(tmp_path, "acme.play", body=playback_plugin_source("acme.play"))
    write_plugin(tmp_path, "acme.default", body=playback_plugin_source("acme.default", capabilities=None))

    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.play")
    assert manager.has_playback_plugin("acme.play")
    assert not manager.has_film_plugin("acme.play")
    names = {failure.name for failure in manager.failures}
    assert "acme.default" in names
    assert any("film_metadata" in failure.error or "PlaybackPlugin" in failure.error for failure in manager.failures)


def test_playback_plugin_cannot_enter_content_routes() -> None:
    manager = PluginManager({"acme.play": FakePlaybackPlugin()}, [])
    hot = HotSettings.model_validate({"scraping": {"content_routes": {"censored": ["acme.play"]}}})
    with pytest.raises(ValueError, match="cannot provide film metadata"):
        manager.validate_hot_settings(hot)


def test_playback_plugin_not_in_route_schema() -> None:
    manager = PluginManager({"acme.play": FakePlaybackPlugin()}, [])
    schema = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    defs = schema.get("$defs")
    assert isinstance(defs, dict)
    scraping = defs.get("ScrapingConfig")
    assert isinstance(scraping, dict)
    properties = scraping.get("properties")
    assert isinstance(properties, dict)
    content_routes = properties.get("content_routes")
    assert isinstance(content_routes, dict)
    additional = content_routes.get("additionalProperties")
    assert isinstance(additional, dict)
    items = additional.get("items")
    assert isinstance(items, dict)
    enum = items.get("enum")
    assert isinstance(enum, list)
    assert "acme.play" not in enum


@pytest.mark.asyncio
async def test_crawler_factory_skips_playback_only_plugin(tmp_path: Path) -> None:
    manager = PluginManager({"acme.play": FakePlaybackPlugin()}, [])
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.play": PluginConfig()},
    )
    assert await factory.get("acme.play") is None


# ---------------------------------------------------------------------------
# P4 任务 1: 契约底座 (双家族描述符 + v2 版本策略)
# ---------------------------------------------------------------------------


def extension_plugin_source(
    plugin_id: str,
    *,
    kinds: str = '"watermark_style"',
    api_version: str | None = None,
    extension_id: str | None = None,
    with_descriptor: bool = False,
) -> str:
    """生成仅扩展贡献的插件源码; kinds 传 ExtensionKind 值的字面量."""
    id_expr = f"{extension_id!r}" if extension_id is not None else f"{plugin_id!r}"
    version_arg = f", api_version={api_version!r}" if api_version is not None else ""
    descriptor_block = (
        """
    @classmethod
    def descriptor(cls):
        from amane.plugin import FilmSourcePlugin  # noqa: F401

        raise NotImplementedError
"""
        if with_descriptor
        else ""
    )
    return f"""
from amane.plugin import ExtensionDescriptor, WatermarkStyleExtension, WatermarkStyleProvider


class _Styles(WatermarkStyleProvider):
    def styles(self):
        return ("{plugin_id.split(".")[0]}-test",)

    def stamp(self, style, stem):
        return None


class Plugin(WatermarkStyleExtension):
{descriptor_block}
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id={id_expr},
                version="0.1.0"{version_arg},
                kind={kinds},
                summary="test extension",
            ),
        )

    def build_styles(self, context, config):
        return _Styles()
"""


V1_MIXED_BODY = """
from amane.plugin import (
    ExtensionDescriptor,
    FilmSourcePlugin,
    SourceCapability,
    SourceDescriptor,
    WatermarkStyleProvider,
)


class _Styles(WatermarkStyleProvider):
    def styles(self):
        return ()

    def stamp(self, style, stem):
        return None


class Plugin(FilmSourcePlugin):
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(
            id="acme.v1mixed",
            name="Mixed",
            api_version="1",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
        )

    def build(self, context, config):
        raise NotImplementedError

    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(id="acme.v1mixed", version="0.1.0", kind="watermark_style", summary="mixed"),
        )
"""


def test_api_version_v1_plugin_still_loads(tmp_path: Path) -> None:
    """显式声明 "1" 的 v1 插件在新宿主照常加载 (双版本策略)."""
    write_plugin(tmp_path, "acme.v1legacy", api_version="1")
    manager = PluginManager.discover(tmp_path)
    assert manager.has_film_plugin("acme.v1legacy")
    assert not manager.failures


def test_api_version_v1_rejects_new_capabilities(tmp_path: Path) -> None:
    """v1 契约不含 actor/poster 能力: 声明即拒绝 (新契约对 "1" 插件不可见)."""
    body = plugin_source("acme.v1poster", api_version="1").replace(
        "SourceCapability.FILM_METADATA", "SourceCapability.POSTER_SOURCE"
    )
    write_plugin(tmp_path, "acme.v1poster", body=body)
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.v1poster")
    assert any("api_version '1'" in failure.error for failure in manager.failures)


def test_api_version_v1_rejects_extensions(tmp_path: Path) -> None:
    """v1 契约不含扩展: descriptor 与 extensions 混合声明 "1" → 拒绝."""
    write_plugin(tmp_path, "acme.v1mixed", body=V1_MIXED_BODY)
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.v1mixed")
    assert any("api_version '1'" in failure.error for failure in manager.failures)


def test_api_version_v3_rejected(tmp_path: Path) -> None:
    write_plugin(tmp_path, "acme.future3", api_version="3")
    manager = PluginManager.discover(tmp_path)
    assert any("unsupported plugin API version" in failure.error for failure in manager.failures)


def test_extension_only_plugin_loads(tmp_path: Path) -> None:
    write_plugin(tmp_path, "acme.extonly", body=extension_plugin_source("acme.extonly"))
    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.extonly")
    assert not manager.has_film_plugin("acme.extonly")
    assert manager.extension("acme.extonly", ExtensionKind.WATERMARK_STYLE) is not None
    assert manager.extension_ids(ExtensionKind.WATERMARK_STYLE) == frozenset({"acme.extonly"})
    assert not manager.failures


def test_extension_kind_duplicate_rejected(tmp_path: Path) -> None:
    body = extension_plugin_source("acme.dup").replace(
        "            ),\n        )\n\n    def build_styles",
        "            ),\n            ExtensionDescriptor(\n"
        '                id="acme.dup", version="0.1.0", kind="watermark_style", summary="dup"\n'
        "            ),\n        )\n\n    def build_styles",
    )
    write_plugin(tmp_path, "acme.dup", body=body)
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.dup")
    assert any("kind" in failure.error for failure in manager.failures)


def test_extension_id_must_match_plugin_dir(tmp_path: Path) -> None:
    write_plugin(tmp_path, "acme.extonly", body=extension_plugin_source("acme.extonly", extension_id="acme.other"))
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.extonly")
    assert any("do not match directory name" in failure.error for failure in manager.failures)


def test_plugin_must_contribute_something(tmp_path: Path) -> None:
    """既无 descriptor 又无扩展贡献 → 发现失败."""
    body = """
from amane.plugin import WatermarkStyleExtension, WatermarkStyleProvider


class _Noop(WatermarkStyleProvider):
    def styles(self):
        return ()

    def stamp(self, style, stem):
        return None


class Plugin(WatermarkStyleExtension):
    def build_styles(self, context, config):
        return _Noop()
"""
    write_plugin(tmp_path, "acme.empty", body=body)
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.empty")
    assert any("must contribute" in failure.error for failure in manager.failures)


def test_unknown_extension_kind_ignored(tmp_path: Path) -> None:
    """未知 kind 只记 warning 并忽略该扩展, 插件其余贡献照常加载."""
    body = """
from amane.plugin import (
    ExtensionDescriptor,
    FilmSourcePlugin,
    SourceCapability,
    SourceDescriptor,
    WatermarkStyleProvider,
)


class _Styles(WatermarkStyleProvider):
    def styles(self):
        return ()

    def stamp(self, style, stem):
        return None


class Plugin(FilmSourcePlugin):
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(
            id="acme.holo",
            name="Holo",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
        )

    def build(self, context, config):
        raise NotImplementedError

    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(id="acme.holo", version="0.1.0", kind="holographic", summary="future"),
        )
"""
    write_plugin(tmp_path, "acme.holo", body=body)
    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.holo")
    assert manager.has_film_plugin("acme.holo")
    assert manager.extension("acme.holo", ExtensionKind.WATERMARK_STYLE) is None
    assert not manager.failures


def test_poster_source_capability_member() -> None:
    assert SourceCapability.POSTER_SOURCE == "poster_source"


def test_descriptor_genders_field() -> None:
    descriptor = SourceDescriptor(id="acme.g", name="G", genders=frozenset({ActorGender.FEMALE}))
    assert descriptor.genders == frozenset({ActorGender.FEMALE})
    assert SourceDescriptor(id="acme.g", name="G").genders is None


def test_extension_descriptor_rejects_unknown_kind_shape() -> None:
    """kind 是宿主解释的字符串字段: 模型层不限定取值 (未知值由发现期降级)."""
    descriptor = ExtensionDescriptor(id="acme.x", version="0.1.0", kind="holographic", summary="")
    assert descriptor.kind == "holographic"


@pytest.mark.parametrize(
    ("body", "error"),
    [
        pytest.param(
            plugin_source("acme.actorcap", api_version="2").replace(
                "SourceCapability.FILM_METADATA", "SourceCapability.ACTOR_PROFILE"
            ),
            "actor_profile",
            id="actor-cap-without-actor-class",
        ),
        pytest.param(
            plugin_source("acme.postercap", api_version="2").replace(
                "SourceCapability.FILM_METADATA", "SourceCapability.POSTER_SOURCE"
            ),
            "poster_source",
            id="poster-cap-without-poster-class",
        ),
    ],
)
def test_source_capability_requires_matching_class(tmp_path: Path, body: str, error: str) -> None:
    write_plugin(tmp_path, "acme.mismatch", body=body)
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.mismatch")
    assert any(error in failure.error for failure in manager.failures)


def test_extension_class_requires_declared_kind(tmp_path: Path) -> None:
    """类提供 build_styles 但 extensions() 未声明 watermark_style → 拒绝."""
    body = """
from amane.plugin import (
    FilmSourcePlugin,
    SourceCapability,
    SourceDescriptor,
    WatermarkStyleExtension,
    WatermarkStyleProvider,
)


class _Styles(WatermarkStyleProvider):
    def styles(self):
        return ()

    def stamp(self, style, stem):
        return None


class Plugin(FilmSourcePlugin, WatermarkStyleExtension):
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(
            id="acme.undeclared",
            name="Undeclared",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
        )

    def build(self, context, config):
        raise NotImplementedError

    def build_styles(self, context, config):
        return _Styles()
"""
    write_plugin(tmp_path, "acme.undeclared", body=body)
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.undeclared")
    assert any("watermark_style" in failure.error for failure in manager.failures)


# ---------------------------------------------------------------------------
# P4 任务 2: 人脸检测后端 (MetadataConfig.face_detector + 引用校验 + schema 注入)
# ---------------------------------------------------------------------------


def face_detector_plugin_source(plugin_id: str) -> str:
    """生成仅 FACE_DETECTOR 扩展贡献的插件源码."""
    return f"""
from amane.plugin import ExtensionDescriptor, FaceDetectorExtension, FaceDetectorProvider


class _Detector:
    def setInputSize(self, size):
        return None

    def detect(self, image):
        return 0, None


class _Provider(FaceDetectorProvider):
    def create(self):
        return _Detector()


class Plugin(FaceDetectorExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id={plugin_id!r},
                version="0.1.0",
                kind="face_detector",
                summary="test face detector",
            ),
        )

    def build_detector(self, context, config):
        return _Provider()
"""


class _TrivialDetector:
    def setInputSize(self, size: tuple[int, int]) -> None:
        return None

    def detect(self, image: object) -> tuple[int, object]:
        return 0, None


class _TrivialDetectorProvider(FaceDetectorProvider):
    def __init__(self) -> None:
        self.create_calls = 0

    def create(self) -> _TrivialDetector:
        self.create_calls += 1
        return _TrivialDetector()


class FakeFaceDetectorPlugin(FaceDetectorExtension):
    """仅扩展贡献的插件替身: 声明 face_detector kind, build_detector 记录构建参数."""

    def __init__(self) -> None:
        self.provider = _TrivialDetectorProvider()

    @classmethod
    def extensions(cls) -> tuple[ExtensionDescriptor, ...]:
        return (
            ExtensionDescriptor(
                id="acme.det",
                version="0.1.0",
                kind=ExtensionKind.FACE_DETECTOR.value,
                summary="fake face detector",
            ),
        )

    def build_detector(self, context: PluginContext, config: BaseModel) -> FaceDetectorProvider:
        assert context.source_id == "acme.det"
        assert context.data_dir.name == "acme.det"
        return self.provider


def face_detector_manager() -> PluginManager:
    return PluginManager({"acme.det": FakeFaceDetectorPlugin()}, [])


def face_detector_hot(**metadata: object) -> HotSettings:
    return HotSettings.model_validate({"metadata": {"face_detector": "acme.det", **metadata}})


def test_face_detector_unknown_rejected_on_write() -> None:
    """显式写入引用未注册 id → ValueError (422 口径, 非 ValidationError)."""
    manager = plugin_manager()
    hot = HotSettings.model_validate({"metadata": {"face_detector": "acme.gone"}})
    with pytest.raises(ValueError, match=r"acme\.gone") as excinfo:
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)


def test_face_detector_disabled_rejected_on_write() -> None:
    """显式写入引用已禁用插件 → ValueError (422 口径); 启用后 strict 校验通过."""
    manager = face_detector_manager()
    hot = HotSettings.model_validate(
        {
            "metadata": {"face_detector": "acme.det"},
            "plugins": {"acme.det": {"config": {}, "enabled": False}},
        }
    )
    with pytest.raises(ValueError, match=r"acme\.det") as excinfo:
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    enabled = HotSettings.model_validate(
        {
            "metadata": {"face_detector": "acme.det"},
            "plugins": {"acme.det": {"config": {}, "enabled": True}},
        }
    )
    manager.validate_hot_settings(enabled, require_available=False, strict_reference_checks=True)


def test_face_detector_missing_tolerated_on_lifecycle(caplog: pytest.LogCaptureFixture) -> None:
    """bootstrap/卸载路径引用失效 → warning 容忍, 不阻断 (未注册与已禁用同样容忍)."""
    manager = face_detector_manager()
    gone = HotSettings.model_validate({"metadata": {"face_detector": "acme.gone"}})
    disabled = HotSettings.model_validate(
        {
            "metadata": {"face_detector": "acme.det"},
            "plugins": {"acme.det": {"config": {}, "enabled": False}},
        }
    )
    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        manager.validate_hot_settings(gone, require_available=False)
        manager.validate_hot_settings(disabled, require_available=False)
    assert "acme.gone" in caplog.text
    assert "disabled" in caplog.text


def test_face_detector_schema_enum_injected(tmp_path: Path) -> None:
    """augment_config_schema 的 face_detector enum 含内置 yunet 与声明 FACE_DETECTOR 的插件 id."""
    write_plugin(tmp_path, "acme.det", body=face_detector_plugin_source("acme.det"))
    write_plugin(tmp_path, "acme.other", body=plugin_source("acme.other"))
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    defs = schema.get("$defs")
    assert isinstance(defs, dict)
    metadata = defs.get("MetadataConfig")
    assert isinstance(metadata, dict)
    properties = metadata.get("properties")
    assert isinstance(properties, dict)
    field = properties.get("face_detector")
    assert isinstance(field, dict)
    assert field.get("enum") == ["yunet", "acme.det"]

    empty = PluginManager({}, []).augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    empty_defs = empty.get("$defs")
    assert isinstance(empty_defs, dict)
    empty_metadata = empty_defs.get("MetadataConfig")
    assert isinstance(empty_metadata, dict)
    empty_properties = empty_metadata.get("properties")
    assert isinstance(empty_properties, dict)
    empty_field = empty_properties.get("face_detector")
    assert isinstance(empty_field, dict)
    assert empty_field.get("enum") == ["yunet"]


def test_face_detector_schema_enum_filters_disabled(tmp_path: Path) -> None:
    """face_detector enum 只含内置缺省值与已启用插件的贡献 (设计 §4.7); hot.plugins 未列条目视为启用."""
    write_plugin(tmp_path, "acme.det", body=face_detector_plugin_source("acme.det"))
    write_plugin(tmp_path, "acme.det2", body=face_detector_plugin_source("acme.det2"))
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(
        HotSettings.model_json_schema(),
        hot=HotSettings.model_validate(
            {"metadata": {"face_detector": "acme.det"}, "plugins": {"acme.det2": {"config": {}, "enabled": False}}}
        ),
    )
    assert schema_enum(schema, "MetadataConfig", "properties", "face_detector") == ["yunet", "acme.det"]

    all_enabled = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    assert schema_enum(all_enabled, "MetadataConfig", "properties", "face_detector") == [
        "yunet",
        "acme.det",
        "acme.det2",
    ]


def test_crawler_factory_builds_face_detector(tmp_path: Path) -> None:
    """工厂解析口: 插件实例经 build_detector 构建, 实例缓存复用; 禁用与未注册 id 返回 None."""
    write_plugin(tmp_path, "acme.det", body=face_detector_plugin_source("acme.det"))
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.det": PluginConfig()},
    )
    builder = factory.face_detector_builder()
    detector = builder("acme.det")
    assert detector is not None
    assert builder("acme.det") is detector  # 实例缓存: 同一实例复用
    assert builder("acme.gone") is None

    disabled = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.det": PluginConfig(enabled=False)},
    )
    assert disabled.face_detector_builder()("acme.det") is None


# ---------------------------------------------------------------------------
# P4 任务 3: 水印样式 (style_names 发现期校验 + 工厂样式解析口)
# ---------------------------------------------------------------------------


def watermark_style_plugin_source(
    plugin_id: str, declared: tuple[str, ...], *, served: tuple[str, ...] | None = None
) -> str:
    """生成 WATERMARK_STYLE 扩展贡献的插件源码; served 为 provider.styles() 运行期返回 (缺省与声明一致)."""
    served_value = repr(declared) if served is None else repr(served)
    return f"""
from amane.plugin import ExtensionDescriptor, WatermarkStyleExtension, WatermarkStyleProvider


class _Provider(WatermarkStyleProvider):
    def styles(self):
        return {served_value}

    def stamp(self, style, stem):
        return None


class Plugin(WatermarkStyleExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id={plugin_id!r},
                version="0.1.0",
                kind="watermark_style",
                summary="test watermark styles",
                style_names={declared!r},
            ),
        )

    def build_styles(self, context, config):
        return _Provider()
"""


def test_style_name_conflict_rejected(tmp_path: Path) -> None:
    """样式名 "default" 与插件间重名 → 发现失败 (PluginLoadFailure); 无冲突的插件照常加载."""
    write_plugin(tmp_path, "acme.reserved", body=watermark_style_plugin_source("acme.reserved", ("default",)))
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.reserved")
    assert any("default" in failure.error for failure in manager.failures)

    write_plugin(tmp_path, "acme.a", body=watermark_style_plugin_source("acme.a", ("blue",)))
    write_plugin(tmp_path, "acme.b", body=watermark_style_plugin_source("acme.b", ("blue",)))
    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.a")
    assert not manager.has_plugin("acme.b")
    assert any("blue" in failure.error and "acme.a" in failure.error for failure in manager.failures)


def test_style_conflict_does_not_pollute_claim_table(tmp_path: Path) -> None:
    """多名字插件中途冲突 → 整体失败且先校验过的名字不落表: 后续插件用该名字应能正常加载."""
    write_plugin(tmp_path, "aa.bb", body=watermark_style_plugin_source("aa.bb", ("blue",)))
    write_plugin(tmp_path, "ac.bb", body=watermark_style_plugin_source("ac.bb", ("red", "blue")))
    write_plugin(tmp_path, "ad.bb", body=watermark_style_plugin_source("ad.bb", ("red",)))
    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("aa.bb")
    assert not manager.has_plugin("ac.bb")
    assert any("blue" in failure.error and "aa.bb" in failure.error for failure in manager.failures)
    assert manager.has_plugin("ad.bb")


@pytest.mark.parametrize("style", ["Blue", "", "a b", "old/red", "old.red", "默认"])
def test_style_name_pattern_rejected(tmp_path: Path, style: str) -> None:
    """违反 ^[a-z0-9_-]+$ 的样式名 → 发现失败; 合法名照常加载."""
    write_plugin(tmp_path, "acme.style", body=watermark_style_plugin_source("acme.style", (style,)))
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.style")
    assert manager.failures

    write_plugin(tmp_path, "acme.valid", body=watermark_style_plugin_source("acme.valid", ("old_red", "v-2")))
    assert PluginManager.discover(tmp_path).has_plugin("acme.valid")


def test_style_names_only_on_watermark_kind() -> None:
    """style_names 声明面: 仅 watermark_style 扩展可非空; 同一描述符内不得重复."""
    descriptor = ExtensionDescriptor(id="acme.style", kind="watermark_style", style_names=("blue",))
    assert descriptor.style_names == ("blue",)
    assert ExtensionDescriptor(id="acme.style", kind="watermark_style").style_names == ()
    with pytest.raises(ValidationError, match="style_names"):
        ExtensionDescriptor(id="acme.det", kind="face_detector", style_names=("blue",))
    with pytest.raises(ValidationError, match="more than once"):
        ExtensionDescriptor(id="acme.style", kind="watermark_style", style_names=("blue", "blue"))


def test_crawler_factory_resolves_watermark_style(tmp_path: Path) -> None:
    """工厂样式解析口: 声明 style_names 命中 → build_styles 构建并缓存 provider; 未注册/已禁用 → None."""
    write_plugin(tmp_path, "acme.style", body=watermark_style_plugin_source("acme.style", ("blue", "navy")))
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.style": PluginConfig()},
    )
    builder = factory.watermark_style_builder()
    source = builder("blue")
    assert source is not None
    assert builder("blue") is source  # 实例缓存: 同一 provider 复用
    assert builder("navy") is source  # 同插件贡献的多个样式共享同一 provider
    assert builder("green") is None  # 未注册样式名
    assert builder("default") is None

    disabled = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.style": PluginConfig(enabled=False)},
    )
    assert disabled.watermark_style_builder()("blue") is None


def test_plugin_undeclared_runtime_style_warned(tmp_path: Path) -> None:
    """provider.styles() 返回超出声明的样式名 → warning 忽略; 宿主按声明集合解析."""
    write_plugin(
        tmp_path,
        "acme.style",
        body=watermark_style_plugin_source("acme.style", ("blue",), served=("blue", "extra")),
    )
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.style": PluginConfig()},
    )
    builder = factory.watermark_style_builder()
    with capture_logs() as logs:
        assert builder("blue") is not None
    assert any(
        entry.get("event") == "plugin watermark styles not declared, ignored" and "extra" in entry.get("styles", ())
        for entry in logs
    )
    assert builder("extra") is None  # 运行期多出的样式名不参与解析


# ---------------------------------------------------------------------------
# P4 任务 4: 演员来源 (ACTOR_PROFILE/ACTOR_IMAGE 插件接线 + 引用校验 + schema 注入)
# ---------------------------------------------------------------------------


def actor_plugin_source(
    plugin_id: str, *, capabilities: str = "SourceCapability.ACTOR_PROFILE", genders: str = "None"
) -> str:
    """生成演员源插件源码; capabilities / genders 为 descriptor 对应字段的字面量."""
    return f"""
from pydantic import BaseModel, ConfigDict

from amane.plugin import (
    ActorGender,
    ActorMetadata,
    ActorSourcePlugin,
    ActorSourceProvider,
    SourceCapability,
    SourceDescriptor,
)


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Provider(ActorSourceProvider):
    async def fetch(self, name):
        return ActorMetadata(name=name, overview="from {plugin_id}")


class Plugin(ActorSourcePlugin):
    @classmethod
    def descriptor(cls):
        return SourceDescriptor(
            id={plugin_id!r},
            name="Actor plugin",
            version="0.1.0",
            capabilities=frozenset({{{capabilities}}}),
            genders={genders},
        )

    def build_actor(self, context, config):
        return _Provider()
"""


class FakeActorPlugin(ActorSourcePlugin):
    """演员源插件替身: descriptor 声明 ACTOR_PROFILE, build_actor 校验上下文并返回固定 provider."""

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.actor",
            name="Actor plugin",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.ACTOR_PROFILE}),
        )

    def build_actor(self, context: PluginContext, config: BaseModel) -> ActorSourceProvider:
        assert context.source_id == "acme.actor"
        assert context.data_dir.name == "acme.actor"
        return _StaticActorProvider("from acme.actor")


class _StaticActorProvider(ActorSourceProvider):
    def __init__(self, overview: str) -> None:
        self._overview = overview

    async def fetch(self, name: str) -> ActorMetadata | None:
        return ActorMetadata(name=name, overview=self._overview)


def actor_manager() -> PluginManager:
    return PluginManager({"acme.actor": FakeActorPlugin()}, [])


def actor_hot(payload: dict[str, object]) -> HotSettings:
    return HotSettings.model_validate(payload)


@pytest.mark.asyncio
async def test_actor_plugin_dispatched(tmp_path: Path) -> None:
    """get_actor 命中插件 provider (实例缓存复用); 未注册与已禁用返回 None."""
    write_plugin(tmp_path, "acme.actor", body=actor_plugin_source("acme.actor"))
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.actor": PluginConfig()},
    )
    crawler = await factory.get_actor("acme.actor")
    assert crawler is not None
    meta = await crawler.fetch("Alice")
    assert meta is not None
    assert meta.name == "Alice"
    assert meta.overview == "from acme.actor"
    assert await factory.get_actor("acme.actor") is crawler  # 实例缓存: 同一实例复用
    assert await factory.get_actor("acme.gone") is None

    disabled = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.actor": PluginConfig(enabled=False)},
    )
    assert await disabled.get_actor("acme.actor") is None


def test_actor_sites_schema_includes_plugin(tmp_path: Path) -> None:
    """augment_config_schema 的 profile_sites/image_sites enum 含内置站与声明对应能力的插件 id."""
    write_plugin(tmp_path, "acme.actor", body=actor_plugin_source("acme.actor"))
    write_plugin(
        tmp_path, "acme.img", body=actor_plugin_source("acme.img", capabilities="SourceCapability.ACTOR_IMAGE")
    )
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    defs = schema.get("$defs")
    assert isinstance(defs, dict)
    actor = defs.get("ActorScrapingConfig")
    assert isinstance(actor, dict)
    properties = actor.get("properties")
    assert isinstance(properties, dict)
    profile = properties.get("profile_sites")
    assert isinstance(profile, dict)
    profile_items = profile.get("items")
    assert isinstance(profile_items, dict)
    assert profile_items.get("enum") == [*list(ACTOR_PROFILE_SITES), "acme.actor"]
    assert profile.get("x-ordered") is True
    image = properties.get("image_sites")
    assert isinstance(image, dict)
    image_items = image.get("items")
    assert isinstance(image_items, dict)
    assert image_items.get("enum") == [*list(ACTOR_IMAGE_SITES), "acme.img"]

    empty = PluginManager({}, []).augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    empty_defs = empty.get("$defs")
    assert isinstance(empty_defs, dict)
    empty_actor = empty_defs.get("ActorScrapingConfig")
    assert isinstance(empty_actor, dict)
    empty_properties = empty_actor.get("properties")
    assert isinstance(empty_properties, dict)
    empty_profile = empty_properties.get("profile_sites")
    assert isinstance(empty_profile, dict)
    assert empty_profile.get("items") == {"type": "string", "enum": list(ACTOR_PROFILE_SITES)}


def test_actor_sites_schema_enum_filters_disabled(tmp_path: Path) -> None:
    """profile_sites/image_sites enum 只含内置站与已启用插件 id (设计 §4.7)."""
    write_plugin(tmp_path, "acme.actor", body=actor_plugin_source("acme.actor"))
    write_plugin(
        tmp_path,
        "acme.actor2",
        body=actor_plugin_source("acme.actor2", capabilities="SourceCapability.ACTOR_PROFILE"),
    )
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(
        HotSettings.model_json_schema(),
        hot=HotSettings.model_validate({"plugins": {"acme.actor2": {"config": {}, "enabled": False}}}),
    )
    assert schema_enum(schema, "ActorScrapingConfig", "properties", "profile_sites", "items") == [
        *list(ACTOR_PROFILE_SITES),
        "acme.actor",
    ]


def test_actor_sites_unknown_rejected_on_write() -> None:
    """显式写入引用未注册插件 → ValueError (422 口径, 非 ValidationError); 已启用的插件引用通过."""
    manager = actor_manager()
    hot = actor_hot({"actor_scraping": {"profile_sites": ["minnano", "acme.gone"]}})
    with pytest.raises(ValueError, match=r"acme\.gone") as excinfo:
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    ok = actor_hot({"actor_scraping": {"profile_sites": ["minnano", "acme.actor"]}})
    manager.validate_hot_settings(ok, require_available=False, strict_reference_checks=True)


def test_actor_sites_disabled_rejected_on_write() -> None:
    """显式写入引用已禁用插件 → ValueError (422 口径); 未声明演员能力的插件 id 同样按不可用拒绝."""
    manager = actor_manager()
    hot = actor_hot(
        {
            "actor_scraping": {"profile_sites": ["acme.actor"]},
            "plugins": {"acme.actor": {"config": {}, "enabled": False}},
        }
    )
    with pytest.raises(ValueError, match=r"acme\.actor") as excinfo:
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    enabled = actor_hot(
        {
            "actor_scraping": {"profile_sites": ["acme.actor"]},
            "plugins": {"acme.actor": {"config": {}, "enabled": True}},
        }
    )
    manager.validate_hot_settings(enabled, require_available=False, strict_reference_checks=True)

    film_only = actor_hot({"actor_scraping": {"profile_sites": ["acme.fake"]}})
    with pytest.raises(ValueError, match=r"acme\.fake"):
        plugin_manager().validate_hot_settings(film_only, require_available=False, strict_reference_checks=True)


def test_actor_sites_missing_tolerated_on_lifecycle(caplog: pytest.LogCaptureFixture) -> None:
    """bootstrap/卸载路径引用失效 → warning 容忍, 不阻断 (未注册与已禁用同样容忍)."""
    manager = actor_manager()
    gone = actor_hot({"actor_scraping": {"profile_sites": ["acme.gone"]}})
    disabled = actor_hot(
        {
            "actor_scraping": {"profile_sites": ["acme.actor"]},
            "plugins": {"acme.actor": {"config": {}, "enabled": False}},
        }
    )
    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        manager.validate_hot_settings(gone, require_available=False)
        manager.validate_hot_settings(disabled, require_available=False)
    assert "acme.gone" in caplog.text
    assert "disabled" in caplog.text


# ---------------------------------------------------------------------------
# P4 任务 5: 海报源 (POSTER_SOURCE 接入聚合 + 校验面 + schema 注入)
# ---------------------------------------------------------------------------


def poster_plugin_source(
    plugin_id: str, *, urls: str = '("https://poster.example/a.jpg", "https://poster.example/b.jpg")'
) -> str:
    """生成海报源插件源码; urls 为 provider.fetch_poster 返回值的字面量."""
    return f"""
from pydantic import BaseModel, ConfigDict

from amane.plugin import (
    PluginContext,
    PosterSourcePlugin,
    PosterSourceProvider,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
)


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Provider(PosterSourceProvider):
    async def fetch_poster(self, query: SearchQuery, options=None) -> tuple[str, ...]:
        return {urls}


class Plugin(PosterSourcePlugin):
    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id={plugin_id!r},
            name="Poster plugin",
            version="0.1.0",
            capabilities=frozenset({{SourceCapability.POSTER_SOURCE}}),
            content_types=frozenset({{"censored"}}),
            urls=("https://poster.example",),
        )

    def build_poster(self, context: PluginContext, config: BaseModel) -> PosterSourceProvider:
        assert context.source_id == {plugin_id!r}
        assert context.data_dir.name == {plugin_id!r}
        return _Provider()
"""


class FakePosterProvider(PosterSourceProvider):
    def __init__(self, urls: tuple[str, ...]) -> None:
        self._urls = urls

    async def fetch_poster(self, query: SearchQuery, options: FetchOptions | None = None) -> tuple[str, ...]:
        return self._urls


class FakePosterPlugin(PosterSourcePlugin):
    """海报源插件替身: descriptor 声明 POSTER_SOURCE, build_poster 校验上下文并返回固定 provider."""

    def __init__(self, urls: tuple[str, ...] = ("https://poster.example/a.jpg",)) -> None:
        self._urls = urls

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.poster",
            name="Poster plugin",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.POSTER_SOURCE}),
            content_types=frozenset({"censored"}),
            urls=("https://poster.example",),
        )

    def build_poster(self, context: PluginContext, config: BaseModel) -> PosterSourceProvider:
        assert context.source_id == "acme.poster"
        assert context.data_dir.name == "acme.poster"
        return FakePosterProvider(self._urls)


def poster_manager(urls: tuple[str, ...] = ("https://poster.example/a.jpg",)) -> PluginManager:
    return PluginManager({"acme.poster": FakePosterPlugin(urls)}, [])


@pytest.mark.asyncio
async def test_poster_source_plugin_dispatched(tmp_path: Path) -> None:
    """工厂按 POSTER_SOURCE 能力构建海报源实例: fetch 产物仅含 poster_urls; 实例缓存复用; 禁用返回 None."""
    write_plugin(tmp_path, "acme.poster", body=poster_plugin_source("acme.poster"))
    manager = PluginManager.discover(tmp_path)
    assert manager.has_poster_plugin("acme.poster")
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.poster": PluginConfig()},
    )
    crawler = await factory.get("acme.poster")
    assert crawler is not None
    result = await crawler.fetch(SearchQuery("TEST-001"))
    assert result is not None
    assert result.poster_urls == ["https://poster.example/a.jpg", "https://poster.example/b.jpg"]
    assert result.title is None  # 海报源不产出标量字段
    assert await factory.get("acme.poster") is crawler  # 实例缓存: 同一实例复用

    disabled = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.poster": PluginConfig(enabled=False)},
    )
    assert await disabled.get("acme.poster") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("urls", "expect"),
    [
        pytest.param("()", None, id="empty-tuple-is-miss"),
        pytest.param('("https://poster.example/a.jpg",)', ["https://poster.example/a.jpg"], id="urls-kept"),
        pytest.param('"https://poster.example/a.jpg"', "raise", id="non-tuple-rejected"),
    ],
)
async def test_poster_source_empty_tuple_no_hit(tmp_path: Path, urls: str, expect: object) -> None:
    """空元组 = 未命中: 适配器转为 None (引擎按未命中处理, 链继续); 非元组返回类型直接抛出."""
    write_plugin(tmp_path, "acme.poster", body=poster_plugin_source("acme.poster", urls=urls))
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.poster": PluginConfig()},
    )
    crawler = await factory.get("acme.poster")
    assert crawler is not None
    if expect == "raise":
        with pytest.raises(TypeError):
            await crawler.fetch(SearchQuery("TEST-001"))
        return
    if expect is None:
        assert await crawler.fetch(SearchQuery("TEST-001")) is None
        return
    result = await crawler.fetch(SearchQuery("TEST-001"))
    assert result is not None
    assert result.poster_urls == expect


def test_poster_id_accepted_in_field_chain() -> None:
    """海报 id 写入 content_routes 与 poster_urls 字段链 → 显式写入口径 (strict) 校验通过."""
    manager = poster_manager()
    hot = HotSettings.model_validate(
        {
            "scraping": {
                "content_routes": {"censored": ["javdb", "acme.poster"]},
                "field_priority": {"poster_urls": ["acme.poster", "javdb"]},
            }
        }
    )
    manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)

    blacklist = HotSettings.model_validate({"scraping": {"field_blacklist": {"poster_urls": ["acme.poster"]}}})
    manager.validate_hot_settings(blacklist, require_available=False, strict_reference_checks=True)


@pytest.mark.parametrize(
    ("mapping", "field"),
    [
        pytest.param("field_priority", "title", id="priority-title"),
        pytest.param("field_priority", "thumb_urls", id="priority-thumb"),
        pytest.param("field_blacklist", "title", id="blacklist-title"),
        pytest.param("field_blacklist", "trailer_urls", id="blacklist-trailer"),
    ],
)
def test_poster_id_rejected_in_non_poster_field(mapping: str, field: str) -> None:
    """海报 id 出现在 poster_urls 以外的字段链 → ValueError (该源提供不了该字段)."""
    manager = poster_manager()
    hot = HotSettings.model_validate({"scraping": {mapping: {field: ["acme.poster"]}}})
    with pytest.raises(ValueError, match=r"acme\.poster"):
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)


def test_poster_source_route_content_type_mismatch() -> None:
    """海报源只进其声明 content_types 的路由; 未声明类型 → ValueError."""
    manager = poster_manager()
    ok = HotSettings.model_validate({"scraping": {"content_routes": {"censored": ["acme.poster"]}}})
    manager.validate_hot_settings(ok, require_available=False, strict_reference_checks=True)
    mismatch = HotSettings.model_validate({"scraping": {"content_routes": {"western": ["acme.poster"]}}})
    with pytest.raises(ValueError, match="does not support content type"):
        manager.validate_hot_settings(mismatch, require_available=False)


def test_poster_source_disabled_reference_tolerated_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    """禁用的海报源可留在路由与字段链 (设计 §4.7 字段链豁免, 与影片源禁用语义一致):
    校验通过 (含显式写入口径), 仅记 warning; 运行期由工厂按禁用跳过."""
    manager = poster_manager()
    hot = HotSettings.model_validate(
        {
            "scraping": {
                "content_routes": {"censored": ["acme.poster"]},
                "field_priority": {"poster_urls": ["acme.poster"]},
            },
            "plugins": {"acme.poster": {"config": {}, "enabled": False}},
        }
    )
    # 显式写入口径 (strict_reference_checks=True) 与生命周期路径同此: 字段链引用不进 strict 机制.
    manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    manager.validate_hot_settings(hot, require_available=False)

    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
        manager.validate_hot_settings(hot, require_available=False)
    assert "disabled" in caplog.text


def test_field_chain_existence_semantics_unchanged(caplog: pytest.LogCaptureFixture) -> None:
    """显式写入口径 (strict) 下字段链引用失效仍是 v1 容忍语义: warning, 不 422 (设计 §4.7).

    卸载后残留的路由引用不阻断写入; 存在性/能力门禁不进 strict_reference_checks 机制.
    hot 中唯一不可用的来源是 acme.gone (javdb 为内置), 该 warning 即其引用失效的记录.
    """
    manager = plugin_manager()
    hot = HotSettings.model_validate({"scraping": {"content_routes": {"censored": ["javdb", "acme.gone"]}}})
    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    assert "unavailable in configuration" in caplog.text


def test_poster_id_in_route_schema(tmp_path: Path) -> None:
    """content_routes/field_priority/field_blacklist 的 enum 注入海报源 id (与 FILM_METADATA id 合一)."""
    write_plugin(tmp_path, "acme.poster", body=poster_plugin_source("acme.poster"))
    write_plugin(tmp_path, "acme.play", body=playback_plugin_source("acme.play"))
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    defs = schema.get("$defs")
    assert isinstance(defs, dict)
    scraping = defs.get("ScrapingConfig")
    assert isinstance(scraping, dict)
    properties = scraping.get("properties")
    assert isinstance(properties, dict)
    for field_name in ("content_routes", "field_priority", "field_blacklist"):
        field = properties.get(field_name)
        assert isinstance(field, dict)
        additional = field.get("additionalProperties")
        assert isinstance(additional, dict)
        items = additional.get("items")
        assert isinstance(items, dict)
        enum = items.get("enum")
        assert isinstance(enum, list)
        assert "acme.poster" in enum, field_name
        assert "acme.play" not in enum, field_name


def test_field_chain_schema_enum_filters_disabled(tmp_path: Path) -> None:
    """字段链 enum: 内置站恒在, 插件贡献只含已启用 id (设计 §4.7); v1 的「全部已发现 id」口径收紧为已启用."""
    write_plugin(tmp_path, "acme.fake", body=plugin_source("acme.fake"))
    write_plugin(tmp_path, "acme.fake2", body=plugin_source("acme.fake2"))
    write_plugin(tmp_path, "acme.poster", body=poster_plugin_source("acme.poster"))
    write_plugin(tmp_path, "acme.poster2", body=poster_plugin_source("acme.poster2"))
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(
        HotSettings.model_json_schema(),
        hot=HotSettings.model_validate(
            {
                "plugins": {
                    "acme.fake2": {"config": {}, "enabled": False},
                    "acme.poster2": {"config": {}, "enabled": False},
                }
            }
        ),
    )
    for field_name in ("content_routes", "field_priority", "field_blacklist"):
        enum = schema_enum(schema, "ScrapingConfig", "properties", field_name, "additionalProperties", "items")
        assert "javdb" in enum, field_name
        assert "acme.fake" in enum and "acme.fake2" not in enum, field_name
        assert "acme.poster" in enum and "acme.poster2" not in enum, field_name


@pytest.mark.asyncio
async def test_poster_id_in_routes_end_to_end(tmp_path: Path) -> None:
    """启用海报插件: 含海报 id 的 content_routes/field_priority 通过显式写入校验, 聚合链含该节点."""
    write_plugin(tmp_path, "acme.poster", body=poster_plugin_source("acme.poster"))
    manager = PluginManager.discover(tmp_path)
    hot = HotSettings.model_validate(
        {
            "scraping": {
                "content_routes": {"censored": ["javdb", "acme.poster"]},
                "field_priority": {"poster_urls": ["acme.poster", "javdb"]},
            }
        }
    )
    # PATCH /config 预览校验口径 (调用点接线归任务 8): require_available=False + strict_reference_checks=True.
    manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)

    fp = compile_priority(
        hot.scraping.content_routes[ContentType.CENSORED], hot.scraping.field_priority, hot.scraping.field_blacklist
    )
    graph = build_graph(fp, {}, poster_sites=frozenset({"acme.poster"}))
    assert [node.site for node in graph.field_chains[MetadataField.POSTER_URLS]] == ["acme.poster", "javdb"]
    poster_chains = [
        field for field, chain in graph.field_chains.items() if any(node.site == "acme.poster" for node in chain)
    ]
    assert poster_chains == [MetadataField.POSTER_URLS]


# ---------------------------------------------------------------------------
# P4 任务 6: 命名模板占位符 (placeholder_names 发现期校验 + 工厂占位符注册表)
# ---------------------------------------------------------------------------


def template_placeholder_plugin_source(
    plugin_id: str, declared: tuple[str, ...], *, served: tuple[str, ...] | None = None
) -> str:
    """生成 TEMPLATE_PLACEHOLDER 扩展贡献的插件源码.

    ``served`` 为 provider.placeholders() 运行期返回的名字集合 (缺省与声明一致); 取值函数读
    metadata.studio, 仅在渲染期被调用.
    """
    served_value = repr(declared) if served is None else repr(served)
    return f"""
from amane.plugin import ExtensionDescriptor, PlaceholderSpec, TemplatePlaceholderExtension, TemplatePlaceholderProvider


class _Provider(TemplatePlaceholderProvider):
    def placeholders(self):
        return tuple(
            PlaceholderSpec(
                name=name,
                description="plugin placeholder",
                value=lambda metadata, file_info, name=name: metadata.studio,
            )
            for name in {served_value}
        )


class Plugin(TemplatePlaceholderExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id={plugin_id!r},
                version="0.1.0",
                kind="template_placeholder",
                summary="test placeholders",
                placeholder_names={declared!r},
            ),
        )

    def build_placeholders(self, context, config):
        return _Provider()
"""


@pytest.mark.parametrize("name", ["Title", "9field", "field?", "a-b", ""])
def test_placeholder_name_pattern_rejected(tmp_path: Path, name: str) -> None:
    """违反 ^[a-z][a-z0-9_]*$ 的占位符名 (含 ? 结尾 / 大写 / 数字开头) → 发现失败; 合法名照常加载."""
    write_plugin(tmp_path, "acme.ph", body=template_placeholder_plugin_source("acme.ph", (name,)))
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.ph")
    assert manager.failures

    write_plugin(tmp_path, "acme.valid", body=template_placeholder_plugin_source("acme.valid", ("field_one",)))
    assert PluginManager.discover(tmp_path).has_plugin("acme.valid")


def test_placeholder_name_conflict_rejected(tmp_path: Path) -> None:
    """占位符名与内置占位符 / dir 别名 / 其它插件重名 → 发现失败; 无冲突的插件照常加载."""
    write_plugin(tmp_path, "acme.builtin", body=template_placeholder_plugin_source("acme.builtin", ("title",)))
    manager = PluginManager.discover(tmp_path)
    assert not manager.has_plugin("acme.builtin")
    assert any("title" in failure.error for failure in manager.failures)

    write_plugin(tmp_path, "acme.alias", body=template_placeholder_plugin_source("acme.alias", ("dir",)))
    assert not PluginManager.discover(tmp_path).has_plugin("acme.alias")

    write_plugin(tmp_path, "acme.a", body=template_placeholder_plugin_source("acme.a", ("field",)))
    write_plugin(tmp_path, "acme.b", body=template_placeholder_plugin_source("acme.b", ("field",)))
    manager = PluginManager.discover(tmp_path)
    assert manager.has_plugin("acme.a")
    assert not manager.has_plugin("acme.b")
    assert any("field" in failure.error and "acme.a" in failure.error for failure in manager.failures)


def test_placeholder_names_only_on_template_placeholder_kind() -> None:
    """placeholder_names 声明面: 仅 template_placeholder 扩展可非空; 同一描述符内不得重复."""
    descriptor = ExtensionDescriptor(id="acme.ph", kind="template_placeholder", placeholder_names=("field",))
    assert descriptor.placeholder_names == ("field",)
    assert ExtensionDescriptor(id="acme.ph", kind="template_placeholder").placeholder_names == ()
    with pytest.raises(ValidationError, match="placeholder_names"):
        ExtensionDescriptor(id="acme.det", kind="face_detector", placeholder_names=("field",))
    with pytest.raises(ValidationError, match="more than once"):
        ExtensionDescriptor(id="acme.ph", kind="template_placeholder", placeholder_names=("field", "field"))


def test_crawler_factory_placeholder_specs(tmp_path: Path) -> None:
    """工厂占位符注册表: 已启用插件的声明命中 → build_placeholders 构建注册表并随工厂缓存; 未启用 → 空."""
    write_plugin(tmp_path, "acme.ph", body=template_placeholder_plugin_source("acme.ph", ("field", "other_field")))
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.ph": PluginConfig()},
    )
    specs = factory.placeholder_specs()
    assert set(specs) == {"field", "other_field"}
    assert factory.placeholder_specs() is specs  # 注册表随工厂实例缓存

    disabled = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.ph": PluginConfig(enabled=False)},
    )
    assert disabled.placeholder_specs() == {}


def test_plugin_undeclared_runtime_placeholder_warned(tmp_path: Path) -> None:
    """provider.placeholders() 返回超出声明的名字 → warning 忽略; 注册表按声明集合收敛."""
    write_plugin(
        tmp_path,
        "acme.ph",
        body=template_placeholder_plugin_source("acme.ph", ("field",), served=("field", "ghost")),
    )
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.ph": PluginConfig()},
    )
    with capture_logs() as logs:
        specs = factory.placeholder_specs()
    assert set(specs) == {"field"}
    assert any("not declared" in event["event"] for event in logs)


def broken_placeholder_provider_plugin_source(plugin_id: str, mode: str) -> str:
    """生成 provider.placeholders() 行为异常的插件源码.

    ``raise``: 调用即抛; ``lazy_break``: 生成器先 yield 一个合法 spec 再抛; ``bad_spec``:
    先 yield 合法 spec 再 yield 非 PlaceholderSpec 对象.
    """
    if mode == "raise":
        impl = "        raise RuntimeError('provider boom')"
    elif mode == "lazy_break":
        impl = (
            "        yield PlaceholderSpec(name='field', description='d', value=lambda m, f: None)\n"
            "        raise RuntimeError('iteration boom')"
        )
    else:
        impl = (
            "        yield PlaceholderSpec(name='field', description='d', value=lambda m, f: None)\n"
            "        yield object()"
        )
    return f"""
from amane.plugin import ExtensionDescriptor, PlaceholderSpec, TemplatePlaceholderExtension, TemplatePlaceholderProvider


class _Provider(TemplatePlaceholderProvider):
    def placeholders(self):
{impl}


class Plugin(TemplatePlaceholderExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id={plugin_id!r},
                version="0.1.0",
                kind="template_placeholder",
                summary="broken provider",
                placeholder_names=("field",),
            ),
        )

    def build_placeholders(self, context, config):
        return _Provider()
"""


@pytest.mark.parametrize("mode", ["raise", "lazy_break", "bad_spec"])
def test_placeholder_provider_failure_degraded(tmp_path: Path, mode: str) -> None:
    """provider.placeholders() 异常按 spec 级降级 (设计「插件失效不中断整理」同待遇).

    调用抛错 → 注册表为空; 迭代中途抛错 → 已收 spec 保留; 坏 spec → 跳过该 spec; 均记 warning.
    """
    write_plugin(tmp_path, "acme.ph", body=broken_placeholder_provider_plugin_source("acme.ph", mode))
    manager = PluginManager.discover(tmp_path)
    factory = CrawlerFactory(
        cast(HttpClient, _FakeHttp()),
        data_dir=tmp_path,
        plugin_manager=manager,
        plugin_configs={"acme.ph": PluginConfig()},
    )
    with capture_logs() as logs:
        specs = factory.placeholder_specs()

    if mode == "raise":
        assert specs == {}
    else:
        assert set(specs) == {"field"}
    assert any(event["log_level"] == "warning" for event in logs)


# ---------------------------------------------------------------------------
# P4 任务 7: 整理策略 (organize.strategy 引用校验分层 + schema 注入, 设计 §4.6/§4.7)
# ---------------------------------------------------------------------------


class FakeOrganizeStrategyPlugin(OrganizeStrategyExtension):
    """仅扩展贡献的插件替身: 声明 organize_strategy kind, 校验类测试不构建 provider."""

    @classmethod
    def extensions(cls) -> tuple[ExtensionDescriptor, ...]:
        return (
            ExtensionDescriptor(
                id="acme.strategy",
                version="0.1.0",
                kind=ExtensionKind.ORGANIZE_STRATEGY.value,
                summary="fake organize strategy",
            ),
        )

    def build_strategy(self, context: PluginContext, config: BaseModel) -> OrganizeStrategyProvider:
        raise AssertionError("validation tests never build a strategy provider")


def organize_strategy_plugin_source(plugin_id: str) -> str:
    """生成仅 ORGANIZE_STRATEGY 扩展贡献的插件源码."""
    return f"""
from amane.plugin import ExtensionDescriptor, OrganizeStrategyExtension, OrganizeStrategyProvider


class _Provider(OrganizeStrategyProvider):
    def apply(self, ctx):
        return None


class Plugin(OrganizeStrategyExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id={plugin_id!r},
                version="0.1.0",
                kind="organize_strategy",
                summary="test organize strategy",
            ),
        )

    def build_strategy(self, context, config):
        return _Provider()
"""


def test_strategy_unknown_rejected_on_write() -> None:
    """显式写入 organize.strategy 引用未注册/已禁用插件 → ValueError (422 口径); 启用后通过; 生命周期容忍."""
    manager = PluginManager({"acme.strategy": FakeOrganizeStrategyPlugin()}, [])
    gone = HotSettings.model_validate({"common": {"strategy": "acme.gone"}})
    with pytest.raises(ValueError, match=r"acme\.gone") as excinfo:
        manager.validate_hot_settings(gone, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    disabled = HotSettings.model_validate(
        {"common": {"strategy": "acme.strategy"}, "plugins": {"acme.strategy": {"config": {}, "enabled": False}}}
    )
    with pytest.raises(ValueError, match=r"acme\.strategy") as excinfo:
        manager.validate_hot_settings(disabled, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    enabled = HotSettings.model_validate(
        {"common": {"strategy": "acme.strategy"}, "plugins": {"acme.strategy": {"config": {}, "enabled": True}}}
    )
    manager.validate_hot_settings(enabled, require_available=False, strict_reference_checks=True)

    # 生命周期路径 (bootstrap / 卸载重建): strict 缺省 → 引用失效 warning 容忍, 不阻断.
    manager.validate_hot_settings(gone, require_available=False)
    manager.validate_hot_settings(disabled, require_available=False)


def test_strategy_schema_enum_injected(tmp_path: Path) -> None:
    """augment_config_schema 的 strategy enum 含空串 (内置默认) 与声明 ORGANIZE_STRATEGY 的插件 id."""
    write_plugin(tmp_path, "acme.strategy", body=organize_strategy_plugin_source("acme.strategy"))
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    defs = schema.get("$defs")
    assert isinstance(defs, dict)
    organize = defs.get("OrganizeCommonConfig")
    assert isinstance(organize, dict)
    properties = organize.get("properties")
    assert isinstance(properties, dict)
    field = properties.get("strategy")
    assert isinstance(field, dict)
    assert field.get("enum") == ["", "acme.strategy"]

    empty = PluginManager({}, []).augment_config_schema(HotSettings.model_json_schema(), hot=HotSettings())
    empty_defs = empty.get("$defs")
    assert isinstance(empty_defs, dict)
    empty_organize = empty_defs.get("OrganizeCommonConfig")
    assert isinstance(empty_organize, dict)
    empty_properties = empty_organize.get("properties")
    assert isinstance(empty_properties, dict)
    empty_field = empty_properties.get("strategy")
    assert isinstance(empty_field, dict)
    assert empty_field.get("enum") == [""]


def test_strategy_schema_enum_filters_disabled(tmp_path: Path) -> None:
    """strategy enum 只含空串 (内置默认) 与已启用插件的贡献 (设计 §4.7)."""
    write_plugin(tmp_path, "acme.strategy", body=organize_strategy_plugin_source("acme.strategy"))
    write_plugin(tmp_path, "acme.strategy2", body=organize_strategy_plugin_source("acme.strategy2"))
    manager = PluginManager.discover(tmp_path)
    schema = manager.augment_config_schema(
        HotSettings.model_json_schema(),
        hot=HotSettings.model_validate({"plugins": {"acme.strategy2": {"config": {}, "enabled": False}}}),
    )
    assert schema_enum(schema, "OrganizeCommonConfig", "properties", "strategy") == ["", "acme.strategy"]


def test_style_claim_survives_placeholder_conflict_of_same_plugin(tmp_path: Path) -> None:
    """跨声明表 all-or-nothing: 同插件样式落表后于占位符冲突失败, 其样式声明不得残留.

    P0 先声明占位符 ``dup``; P1 同时声明样式 ``gold`` 与占位符 ``dup`` → 占位符冲突失败;
    P2 声明样式 ``gold`` 必须成功 (P1 的样式声明已随失败回滚). 对齐 review-R0001
    P4API-IMP-R1-P2-01 的复现场景 (与 835f0fb 单描述符多名字维度同类, 残留在跨表维度).
    """
    placeholder_source = """
from amane.plugin import ExtensionDescriptor, PlaceholderSpec, TemplatePlaceholderExtension, TemplatePlaceholderProvider


class _Specs(TemplatePlaceholderProvider):
    def placeholders(self):
        return (
            PlaceholderSpec(
                name="dup",
                description="conflicting placeholder",
                value=lambda metadata, file_info: None,
            ),
        )


class Plugin(TemplatePlaceholderExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id="aa.hold",
                version="0.1.0",
                kind="template_placeholder",
                summary="holds dup",
                placeholder_names=("dup",),
            ),
        )

    def build_placeholders(self, context, config):
        return _Specs()
"""
    mixed_source = """
from amane.plugin import (
    ExtensionDescriptor,
    PlaceholderSpec,
    TemplatePlaceholderExtension,
    TemplatePlaceholderProvider,
    WatermarkStyleExtension,
    WatermarkStyleProvider,
)


class _Styles(WatermarkStyleProvider):
    def styles(self):
        return ("gold",)

    def stamp(self, style, stem):
        return None


class _Specs(TemplatePlaceholderProvider):
    def placeholders(self):
        return (
            PlaceholderSpec(
                name="dup",
                description="conflicting placeholder",
                value=lambda metadata, file_info: None,
            ),
        )


class Plugin(WatermarkStyleExtension, TemplatePlaceholderExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id="zz.mid",
                version="0.1.0",
                kind="watermark_style",
                summary="declares gold",
                style_names=("gold",),
            ),
            ExtensionDescriptor(
                id="zz.mid",
                version="0.1.0",
                kind="template_placeholder",
                summary="conflicts on dup",
                placeholder_names=("dup",),
            ),
        )

    def build_styles(self, context, config):
        return _Styles()

    def build_placeholders(self, context, config):
        return _Specs()
"""
    later_source = """
from amane.plugin import ExtensionDescriptor, WatermarkStyleExtension, WatermarkStyleProvider


class _Styles(WatermarkStyleProvider):
    def styles(self):
        return ("gold",)

    def stamp(self, style, stem):
        return None


class Plugin(WatermarkStyleExtension):
    @classmethod
    def extensions(cls):
        return (
            ExtensionDescriptor(
                id="zzzz.end",
                version="0.1.0",
                kind="watermark_style",
                summary="wants gold",
                style_names=("gold",),
            ),
        )

    def build_styles(self, context, config):
        return _Styles()
"""
    write_plugin(tmp_path, "aa.hold", body=placeholder_source)
    write_plugin(tmp_path, "zz.mid", body=mixed_source)
    write_plugin(tmp_path, "zzzz.end", body=later_source)

    manager = PluginManager.discover(tmp_path)

    assert manager.has_plugin("aa.hold")
    assert not manager.has_plugin("zz.mid")
    assert manager.has_plugin("zzzz.end"), "P1 的样式声明不得残留 (P4API-IMP-R1-P2-01)"
    failure = next(f for f in manager.failures if f.name == "zz.mid")
    assert "template placeholder" in failure.error
    assert not [f for f in manager.failures if f.name == "zzzz.end"]


# ---------------------------------------------------------------------------
# P5 任务 1: 插件源 per-source 网络策略三腿接线
# (browser = for_source 派生视图 / cookie = PluginContext.site_config 逐请求 / proxy = host 键控)
# ---------------------------------------------------------------------------


class ContextRecordingPlugin(FilmSourcePlugin):
    """记录 build 收到的 PluginContext, 供接线断言读取."""

    def __init__(self) -> None:
        self.context: PluginContext | None = None

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.fake",
            name="Recording plugin",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored"}),
            urls=("https://plugin.example.test",),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        self.context = context
        return FakeProvider()


def site_config_hot(payload: dict[str, object]) -> HotSettings:
    return HotSettings.model_validate({"scraping": {"site_config": payload}})


def browser_http() -> tuple[HttpClient, AsyncMock, AsyncMock]:
    """根 HttpClient + mock web/browser; resolve 固定返回 CAMOUFOX (浏览器可用), 双路径都返回正常页."""
    web = AsyncMock()
    browser = AsyncMock()
    browser.resolve = MagicMock(return_value=BrowserBackendName.CAMOUFOX)
    browser.get_page.return_value = ("<html><body>ok</body></html>", None)
    web.get_text.return_value = "<html><body>ok</body></html>"
    return HttpClient(web=web, browser=browser), web, browser


def test_site_config_unknown_id_strict_422() -> None:
    """strict 写入路径: site_config 引用未注册/已禁用插件 id → ValueError (422 口径); 启用后通过."""
    manager = plugin_manager()
    gone = site_config_hot({"acme.gone": {}})
    with pytest.raises(ValueError, match=r"acme\.gone") as excinfo:
        manager.validate_hot_settings(gone, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    disabled = HotSettings.model_validate(
        {
            "scraping": {"site_config": {"acme.fake": {}}},
            "plugins": {"acme.fake": {"config": {}, "enabled": False}},
        }
    )
    with pytest.raises(ValueError, match=r"acme\.fake") as excinfo:
        manager.validate_hot_settings(disabled, require_available=False, strict_reference_checks=True)
    assert not isinstance(excinfo.value, ValidationError)

    enabled = HotSettings.model_validate(
        {
            "scraping": {"site_config": {"acme.fake": {}}},
            "plugins": {"acme.fake": {"config": {}, "enabled": True}},
        }
    )
    manager.validate_hot_settings(enabled, require_available=False, strict_reference_checks=True)


def test_site_config_missing_tolerated(caplog: pytest.LogCaptureFixture) -> None:
    """生命周期路径 (bootstrap/卸载): site_config 引用未注册/已禁用插件 id → warning 容忍, 不阻断."""
    manager = plugin_manager()
    gone = site_config_hot({"acme.gone": {}})
    disabled = HotSettings.model_validate(
        {
            "scraping": {"site_config": {"acme.fake": {}}},
            "plugins": {"acme.fake": {"config": {}, "enabled": False}},
        }
    )
    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        manager.validate_hot_settings(gone, require_available=False)
        manager.validate_hot_settings(disabled, require_available=False)
    assert "acme.gone" in caplog.text
    assert "disabled" in caplog.text


@pytest.mark.asyncio
async def test_plugin_client_derived_for_source(tmp_path: Path) -> None:
    """browser 腿: site_config 在位 → 插件 context.http_client 为 for_source 派生视图
    (use_browser/browser_backend 覆盖生效)."""
    root, web, browser = browser_http()
    plugin = ContextRecordingPlugin()
    factory = CrawlerFactory(
        root,
        site_configs={
            "acme.fake": SiteConfig(
                use_browser=BrowserMode.ALWAYS,
                browser_backend=BrowserBackendName.CAMOUFOX,
            )
        },
        data_dir=tmp_path,
        plugin_manager=PluginManager({"acme.fake": plugin}, []),
    )
    crawler = await factory.get("acme.fake")
    assert crawler is not None
    context = plugin.context
    assert context is not None
    assert context.http_client is not root

    text = await context.http_client.get_html("https://plugin.example.test/page")
    assert text == "<html><body>ok</body></html>"
    web.get_text.assert_not_awaited()  # use_browser=always → 直连路径不触发
    call = browser.get_page.await_args
    assert call.kwargs["scope"] == "acme.fake"
    assert call.kwargs["backend"] is BrowserBackendName.CAMOUFOX


@pytest.mark.asyncio
async def test_plugin_context_exposes_site_config(tmp_path: Path) -> None:
    """cookie 腿: PluginContext.site_config 送达该插件 id 的 SiteConfig (插件读取后逐请求显式传参)."""
    site_config = SiteConfig(base_url="https://configured.example.test", cookie={"token": "abc"})
    plugin = ContextRecordingPlugin()
    factory = CrawlerFactory(
        HttpClient(web=AsyncMock()),
        site_configs={"acme.fake": site_config},
        data_dir=tmp_path,
        plugin_manager=PluginManager({"acme.fake": plugin}, []),
    )
    crawler = await factory.get("acme.fake")
    assert crawler is not None
    context = plugin.context
    assert context is not None
    delivered = context.site_config
    assert delivered is site_config
    assert delivered is not None
    assert delivered.cookie == {"token": "abc"}


@pytest.mark.asyncio
async def test_plugin_without_site_config_baseline(tmp_path: Path) -> None:
    """无站点配置 → 行为与基线一致: context.http_client 为根客户端, site_config 为 None."""
    root = HttpClient(web=AsyncMock())
    plugin = ContextRecordingPlugin()
    factory = CrawlerFactory(
        root,
        data_dir=tmp_path,
        plugin_manager=PluginManager({"acme.fake": plugin}, []),
    )
    crawler = await factory.get("acme.fake")
    assert crawler is not None
    context = plugin.context
    assert context is not None
    assert context.http_client is root
    assert context.site_config is None


@pytest.mark.asyncio
async def test_builtin_for_source_unchanged() -> None:
    """内置站 for_source 语义零改动: 站点配置在位 → 内置爬虫拿派生视图, use_browser 覆盖照常生效."""
    root, web, browser = browser_http()
    factory = CrawlerFactory(root, site_configs={"javdb": SiteConfig(use_browser=BrowserMode.ALWAYS)})
    crawler = await factory.get("javdb")
    assert isinstance(crawler, JavDBCrawler)
    assert crawler.client is not root

    await crawler.client.get_html("https://javdb.co/search?q=TEST-001")
    web.get_text.assert_not_awaited()
    assert browser.get_page.await_args.kwargs["scope"] == "javdb"


def network_probe_plugin_source(plugin_id: str) -> str:
    """生成探针站点插件: fetch 回传自身 site_config.base_url 并经 context 客户端取 HTML (coexist 断言用)."""
    return f"""
from pydantic import BaseModel, ConfigDict

from amane.plugin import (
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
)


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Provider(FilmSourceProvider):
    def __init__(self, context: PluginContext) -> None:
        self._context = context

    async def fetch(self, query: SearchQuery, options=None) -> MediaMetadata:
        site = self._context.site_config
        title = site.base_url if site is not None else "baseline"
        await self._context.http_client.get_html("https://plugin.example.test/page")
        return MediaMetadata(number=query.number, title=title)


class Plugin(FilmSourcePlugin):
    config_model = _Config

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id={plugin_id!r},
            name="Probe plugin",
            version="0.1.0",
            capabilities=frozenset({{SourceCapability.FILM_METADATA}}),
            content_types=frozenset({{"censored"}}),
            urls=("https://plugin.example.test",),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return _Provider(context)
"""


@pytest.mark.asyncio
async def test_multiple_site_plugins_coexist(tmp_path: Path) -> None:
    """两个站点插件同时装载互不干扰: 各自拿到自己的 site_config 与派生客户端, 网络策略不串线."""
    root, web, browser = browser_http()
    write_plugin(tmp_path, "acme.one", body=network_probe_plugin_source("acme.one"))
    write_plugin(tmp_path, "acme.two", body=network_probe_plugin_source("acme.two"))
    manager = PluginManager.discover(tmp_path)
    assert not manager.failures
    factory = CrawlerFactory(
        root,
        site_configs={
            "acme.one": SiteConfig(base_url="https://one.example.test", use_browser=BrowserMode.ALWAYS),
            "acme.two": SiteConfig(base_url="https://two.example.test"),
        },
        data_dir=tmp_path,
        plugin_manager=manager,
    )
    one = await factory.get("acme.one")
    two = await factory.get("acme.two")
    assert one is not None and two is not None and one is not two

    result_one = await one.fetch(SearchQuery("TEST-001"))
    result_two = await two.fetch(SearchQuery("TEST-001"))
    assert result_one is not None and result_two is not None
    assert result_one.title == "https://one.example.test"
    assert result_two.title == "https://two.example.test"
    # browser 腿互不串线: always 的插件走浏览器 (scope 为其插件 id), 默认 auto 的插件走直连.
    assert browser.get_page.await_count == 1
    assert browser.get_page.await_args.kwargs["scope"] == "acme.one"
    assert web.get_text.await_count == 1


def test_poster_route_with_plugin_id_e2e(tmp_path: Path) -> None:
    """content_routes 引用站点插件 id → 显式写入校验通过, site_config 键随行, 聚合图含该节点 (P4 先例延续)."""
    write_plugin(tmp_path, "acme.carib", body=plugin_source("acme.carib"))
    manager = PluginManager.discover(tmp_path)
    hot = HotSettings.model_validate(
        {
            "scraping": {
                "content_routes": {"censored": ["javdb", "acme.carib"]},
                "site_config": {"acme.carib": {"base_url": "https://acme.example.test"}},
            }
        }
    )
    # PATCH /config 预览校验口径 (同 P4 poster 先例): require_available=False + strict_reference_checks=True.
    manager.validate_hot_settings(hot, require_available=False, strict_reference_checks=True)
    assert hot.scraping.site_config["acme.carib"].base_url == "https://acme.example.test"

    fp = compile_priority(
        hot.scraping.content_routes[ContentType.CENSORED], hot.scraping.field_priority, hot.scraping.field_blacklist
    )
    graph = build_graph(fp, {})
    assert [node.site for node in graph.field_chains[MetadataField.TITLE]] == ["javdb", "acme.carib"]


# ---------------------------------------------------------------------------
# P5 任务 1 审核 P2-3: strict 的存在性/启用性校验只针对本次写入的 site_config 键
# ---------------------------------------------------------------------------


def test_site_config_strict_only_checks_written_keys() -> None:
    """残留键 + 无关写入 → 通过: 历史残留键不阻塞与该插件无关的写入.

    卸载插件后 ``scraping.site_config.<plugin_id>`` 成为残留键; strict 校验只看本次请求
    实际写入的键, 残留键不参与判定.
    """
    manager = plugin_manager()
    hot = site_config_hot({"acme.gone": {}})
    manager.validate_hot_settings(
        hot,
        require_available=False,
        strict_reference_checks=True,
        written_site_config_keys=(),
    )


def test_site_config_strict_rejects_written_unregistered_key() -> None:
    """本次显式写入未注册插件 id 键 → strict 报错 (显式写入须先注册)."""
    manager = plugin_manager()
    hot = site_config_hot({"acme.gone": {}})
    with pytest.raises(ValueError, match=r"acme\.gone"):
        manager.validate_hot_settings(
            hot,
            require_available=False,
            strict_reference_checks=True,
            written_site_config_keys=("acme.gone",),
        )


def test_site_config_strict_rejects_written_disabled_key() -> None:
    """本次显式写入已禁用插件 id 键 → strict 报错 (显式写入须先启用)."""
    manager = plugin_manager()
    hot = HotSettings.model_validate(
        {
            "scraping": {"site_config": {"acme.fake": {}}},
            "plugins": {"acme.fake": {"config": {}, "enabled": False}},
        }
    )
    with pytest.raises(ValueError, match=r"acme\.fake"):
        manager.validate_hot_settings(
            hot,
            require_available=False,
            strict_reference_checks=True,
            written_site_config_keys=("acme.fake",),
        )


def test_site_config_strict_accepts_written_enabled_key() -> None:
    """本次显式写入已启用插件 id 键 → 通过."""
    manager = plugin_manager()
    hot = HotSettings.model_validate(
        {
            "scraping": {"site_config": {"acme.fake": {}}},
            "plugins": {"acme.fake": {"config": {}, "enabled": True}},
        }
    )
    manager.validate_hot_settings(
        hot,
        require_available=False,
        strict_reference_checks=True,
        written_site_config_keys=("acme.fake",),
    )


def test_site_config_lifecycle_path_tolerates_written_missing_key(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """生命周期路径 (require_available=False 且 strict_reference_checks=False) → warning 容忍."""
    manager = plugin_manager()
    hot = site_config_hot({"acme.gone": {}})
    with caplog.at_level(logging.WARNING, logger="amane.plugins.manager"):
        manager.validate_hot_settings(
            hot,
            require_available=False,
            written_site_config_keys=("acme.gone",),
        )
    assert "acme.gone" in caplog.text


@pytest.mark.asyncio
async def test_plugin_site_config_proxy_leg(tmp_path: Path) -> None:
    """proxy 腿: 插件 id 键进入 site_urls 后, 站点代理对该插件 descriptor 的 host 生效.

    三腿中的 proxy 腿由共享 WebClient 的 host 键控表自动承载: 键为插件 id, host 取自
    descriptor.urls 与配置的 base_url, 与内置站同口径.
    """
    hot = HotSettings.model_validate(
        {
            "network": {"proxy": "http://127.0.0.1:7890"},
            "scraping": {
                "site_config": {
                    "acme.fake": {"proxy": "socks5://127.0.0.1:1080", "base_url": "https://mirror.example.test"}
                }
            },
        }
    )
    manager = PluginManager({"acme.fake": ContextRecordingPlugin()}, [])

    stack = build_network_stack(hot, plugin_manager=manager)

    # descriptor.urls 的 host 与配置的 base_url host 均按站点代理发出.
    assert stack.web_client._proxy_for("plugin.example.test") == "socks5://127.0.0.1:1080"
    assert stack.web_client._proxy_for("mirror.example.test") == "socks5://127.0.0.1:1080"
    # 未配置的 host 仍走全局代理.
    assert stack.web_client._proxy_for("never-configured.example.com") == "http://127.0.0.1:7890"
    await stack.web_client.close()


@pytest.mark.asyncio
async def test_plugin_site_config_use_proxy_false_goes_direct(tmp_path: Path) -> None:
    """插件 id 键 ``use_proxy=false`` → 该插件的 host 直连 (站点代理与全局代理都不使用)."""
    hot = HotSettings.model_validate(
        {
            "network": {"proxy": "http://127.0.0.1:7890"},
            "scraping": {"site_config": {"acme.fake": {"use_proxy": False, "proxy": "socks5://127.0.0.1:1080"}}},
        }
    )
    manager = PluginManager({"acme.fake": ContextRecordingPlugin()}, [])

    stack = build_network_stack(hot, plugin_manager=manager)

    assert stack.web_client._proxy_for("plugin.example.test") is None
    assert stack.web_client._proxy_for("never-configured.example.com") == "http://127.0.0.1:7890"
    await stack.web_client.close()


@pytest.mark.asyncio
async def test_plugin_site_config_rate_and_cooldown_legs(tmp_path: Path) -> None:
    """插件 id 键的 rate_limit 与 cooldown_seconds 同样按 host 键控生效 (与内置站同口径)."""
    hot = HotSettings.model_validate(
        {
            "scraping": {
                "site_config": {
                    "acme.fake": {"rate_limit": 3.0, "cooldown_seconds": 7.0},
                }
            }
        }
    )
    manager = PluginManager({"acme.fake": ContextRecordingPlugin()}, [])

    stack = build_network_stack(hot, plugin_manager=manager)

    limiters = stack.web_client._limiters._limiters
    assert limiters["plugin.example.test"].time_period == pytest.approx(1 / 3.0)
    assert stack.web_client._cooldowns.table["plugin.example.test"] == 7.0
    await stack.web_client.close()


class _ContextCapturingPlayback(PlaybackPlugin):
    def __init__(self) -> None:
        self.context: PluginContext | None = None

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="acme.play",
            name="Capture playback",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.PLAYBACK}),
            urls=("https://play.example.test",),
        )

    def build_playback(self, context: PluginContext, config: BaseModel) -> PlaybackProvider:
        self.context = context
        return _NoopPlaybackProvider()


class _NoopPlaybackProvider(PlaybackProvider):
    async def probe(self, query: PlaybackQuery) -> tuple[PlaybackOffer, ...]:
        return ()

    async def resolve(self, query: PlaybackQuery) -> None:
        return None


@pytest.mark.asyncio
async def test_playback_plugin_context_ignores_playback_use_proxy_switch(tmp_path: Path) -> None:
    """playback_use_proxy=false 只影响主机 StreamClient; 插件经 PluginContext 的请求仍走共享 WebClient 的 host 级代理."""
    hot = HotSettings.model_validate({"network": {"proxy": "http://127.0.0.1:7890", "playback_use_proxy": False}})
    plugin = _ContextCapturingPlayback()
    manager = PluginManager({"acme.play": plugin}, [])
    stack = build_network_stack(hot, plugin_manager=manager)
    factory = PlaybackFactory(
        plugin_manager=manager,
        plugin_configs={"acme.play": PluginConfig(enabled=True)},
        http_client=stack.http_client,
        web_client=stack.web_client,
        data_dir=tmp_path,
        proxy=None,
    )
    try:
        provider = factory.provider("acme.play")
        assert provider is not None
        assert plugin.context is not None
        assert plugin.context.web_client is stack.web_client
        assert plugin.context.web_client._proxy_for("play.example.test") == "http://127.0.0.1:7890"
    finally:
        await factory.aclose()
        await stack.web_client.close()
