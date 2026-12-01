from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..crawlers.models import FetchOptions, MediaMetadata, SearchQuery
from ..enums import SiteName
from ..media.crop import DetectorBuilder, FaceDetector
from ..media.watermarks import StyleStampBuilder, StyleStampSource
from ..net.connectivity import ConnectivityOutcome, SkipReason, probe_get
from ..organize.template import PluginPlaceholder
from ..plugins.api import (
    ActorSourceProvider,
    FaceDetectorExtension,
    FilmSourceProvider,
    OrganizeStrategyExtension,
    OrganizeStrategyProvider,
    PlaceholderSpec,
    PluginContext,
    PosterSourceProvider,
    TemplatePlaceholderExtension,
    TemplatePlaceholderProvider,
    WatermarkStyleExtension,
    WatermarkStyleProvider,
)
from ..plugins.manager import PluginManager
from ..plugins.models import ExtensionKind, PluginConfig, SourceDescriptor
from .actor import ActorFetcher, ActorMetadata, GFriendsActorCrawler, actor_registry
from .base import Crawler
from .registry import registry
from .sites import R18DevCrawler

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ..aggregate import CrawlerLike
    from ..config import SiteConfig
    from .actor import ActorCrawler
    from .connectivity import ConnectivityProbe
    from .http import HttpClient
    from .r18dev import R18Database

logger = structlog.get_logger()


class _PluginProviderAdapter(FilmSourceProvider):
    """Validate plugin fetch results as MediaMetadata; errors bubble to invoke_source."""

    def __init__(
        self,
        provider: FilmSourceProvider,
        *,
        http_client: HttpClient,
        descriptor: SourceDescriptor | None = None,
    ) -> None:
        self._provider = provider
        self._http = http_client
        self._descriptor = descriptor

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        result = await self._provider.fetch(query, options)
        if result is None or isinstance(result, MediaMetadata):
            return result
        return MediaMetadata.model_validate(result)

    async def check_connectivity(self) -> ConnectivityOutcome:
        """插件可自定探测入口; 未声明 (``None``) 时按 descriptor 的首个 URL 探测."""
        outcome = await self._provider.check_connectivity()
        if outcome is not None:
            return outcome
        urls = self._descriptor.urls if self._descriptor is not None else ()
        if not urls:
            return ConnectivityOutcome.skipped(SkipReason.NO_URL)
        return await probe_get(self._http.web_client, urls[0])


class _PluginActorProviderAdapter(ActorSourceProvider):
    """Validate plugin actor fetch results as ActorMetadata; errors bubble to invoke_source."""

    def __init__(self, provider: ActorSourceProvider) -> None:
        self._provider = provider

    async def fetch(self, name: str) -> ActorMetadata | None:
        result = await self._provider.fetch(name)
        if result is None or isinstance(result, ActorMetadata):
            return result
        return ActorMetadata.model_validate(result)

    async def check_connectivity(self) -> ConnectivityOutcome | None:
        return await self._provider.check_connectivity()


class _PluginPosterProviderAdapter(FilmSourceProvider):
    """海报源 provider 适配为聚合引擎的取数协议: fetch_poster 的 URL 元组转成仅含 poster_urls 的快照.

    输出只进入 poster_urls 候选序列 (引擎按 descriptor 能力裁剪字段链), 不产出标量字段.
    空元组 = 未命中 → None (与影片源 None 同语义: 记 failed, 不写 raw 快照, 链继续);
    非元组返回类型属插件侧缺陷, 抛 TypeError 交由 invoke_source 记失败.
    """

    def __init__(
        self,
        provider: PosterSourceProvider,
        *,
        http_client: HttpClient,
        descriptor: SourceDescriptor | None = None,
    ) -> None:
        self._provider = provider
        self._http = http_client
        self._descriptor = descriptor

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        result = await self._provider.fetch_poster(query, options)
        if not isinstance(result, tuple):
            raise TypeError("poster provider must return tuple[str, ...]")
        if not result:
            return None
        return MediaMetadata(number=query.number, poster_urls=list(result))

    async def check_connectivity(self) -> ConnectivityOutcome:
        """海报源 provider 不声明自定探测: 按 descriptor 的首个 URL 探测 (与影片插件同款)."""
        urls = self._descriptor.urls if self._descriptor is not None else ()
        if not urls:
            return ConnectivityOutcome.skipped(SkipReason.NO_URL)
        return await probe_get(self._http.web_client, urls[0])


if TYPE_CHECKING:
    # 结构性协议没有运行期检查: 在此静态断言适配器满足工厂下游声明的协议.
    _adapter_crawler_like: type[CrawlerLike] = _PluginProviderAdapter
    _adapter_connectivity_probe: type[ConnectivityProbe] = _PluginProviderAdapter
    _adapter_actor_fetcher: type[ActorFetcher] = _PluginActorProviderAdapter
    _adapter_poster_crawler_like: type[CrawlerLike] = _PluginPosterProviderAdapter
    _adapter_poster_connectivity_probe: type[ConnectivityProbe] = _PluginPosterProviderAdapter


class CrawlerFactory:
    """延迟创建并缓存爬虫. 全部共用一个 HttpClient.

    SiteConfig 在构造期注入; 热重载时工厂与缓存实例一并重建.
    R18Database 为会话级, 不随热重载重建.
    """

    def __init__(
        self,
        http_client: HttpClient,
        site_configs: Mapping[str | SiteName, SiteConfig] | None = None,
        r18_db: R18Database | None = None,
        *,
        data_dir: Path | None = None,
        gfriends_repo: str | None = None,
        plugin_manager: PluginManager | None = None,
        plugin_configs: dict[str, PluginConfig] | None = None,
    ):
        self._http = http_client
        self._site_configs: dict[str, SiteConfig] = {str(k): v for k, v in (site_configs or {}).items()}
        self._r18_db = r18_db
        self._data_dir = data_dir
        self._gfriends_repo = gfriends_repo
        self._plugin_manager = plugin_manager
        self._plugin_configs = plugin_configs or {}
        self._instances: dict[str, Crawler | FilmSourceProvider] = {}
        self._actor_instances: dict[str, ActorCrawler | ActorSourceProvider] = {}
        self._detector_instances: dict[str, FaceDetector] = {}
        self._style_instances: dict[str, WatermarkStyleProvider] = {}
        self._strategy_instances: dict[str, OrganizeStrategyProvider] = {}
        self._style_owners: dict[str, str] | None = None
        self._placeholder_specs: dict[str, PluginPlaceholder] | None = None

    async def get(self, name: str) -> Crawler | FilmSourceProvider | None:
        """内置来源与插件来源共用一份实例缓存; 分派只在此处, 下游只依赖结构性协议."""
        cached = self._instances.get(name)
        if cached is not None:
            return cached

        cls = registry.get(name)
        if cls is not None:
            site_config = self._site_configs.get(name)
            client = self._http.for_source(name, site_config)
            # R18DevCrawler 额外注入只读 DB.
            if cls is R18DevCrawler:
                instance: Crawler = R18DevCrawler(client=client, config=site_config, db=self._r18_db)
            else:
                instance = cls(client=client, config=site_config)
            self._instances[name] = instance
            return instance

        manager = self._plugin_manager
        if manager is None:
            logger.error("crawler not registered", name=name)
            return None
        if manager.has_film_plugin(name):
            return await self._get_plugin(manager, name)
        if manager.has_poster_plugin(name):
            return await self._get_poster_plugin(manager, name)
        logger.error("crawler not registered", name=name)
        return None

    async def _get_plugin(self, manager: PluginManager, name: str) -> FilmSourceProvider | None:
        # 插件禁用返回 None; data_dir 缺失抛 RuntimeError.
        config = self._plugin_configs.get(name, PluginConfig())
        if not config.enabled:
            logger.info("source plugin disabled", source=name)
            return None
        if self._data_dir is None:
            raise RuntimeError("data_dir is required for source plugins")
        site_config = self._site_configs.get(name)
        plugin_dir = self._data_dir / "plugins" / name
        plugin_dir.mkdir(parents=True, exist_ok=True)
        provider = manager.build_plugin_provider(
            name,
            context=PluginContext(
                source_id=name,
                # browser 腿: for_source 派生视图承载 use_browser/browser_backend 覆盖; proxy 腿由
                # 共享 WebClient 的 host 键控表按 site_config 自动承载 (无站点配置回退根客户端, 基线行为).
                http_client=self._http.for_source(name, site_config),
                web_client=self._http.web_client,
                data_dir=plugin_dir,
                # cookie 腿: 配置送达通道, 由插件读取后逐请求显式传参; 未配置为 None (基线行为).
                site_config=site_config,
            ),
            config=config,
        )
        adapter = _PluginProviderAdapter(
            provider,
            http_client=self._http,
            descriptor=manager.descriptor(name),
        )
        self._instances[name] = adapter
        return adapter

    async def _get_poster_plugin(self, manager: PluginManager, name: str) -> FilmSourceProvider | None:
        """构建海报源插件实例; 与影片源共用一份实例缓存, 禁用返回 None (data_dir 缺失抛 RuntimeError)."""
        config = self._plugin_configs.get(name, PluginConfig())
        if not config.enabled:
            logger.info("poster source plugin disabled", source=name)
            return None
        if self._data_dir is None:
            raise RuntimeError("data_dir is required for poster source plugins")
        plugin_dir = self._data_dir / "plugins" / name
        plugin_dir.mkdir(parents=True, exist_ok=True)
        provider = manager.build_poster_provider(
            name,
            context=PluginContext(
                source_id=name,
                http_client=self._http,
                web_client=self._http.web_client,
                data_dir=plugin_dir,
            ),
            config=config,
        )
        adapter = _PluginPosterProviderAdapter(
            provider,
            http_client=self._http,
            descriptor=manager.descriptor(name),
        )
        self._instances[name] = adapter
        return adapter

    async def get_crawlers(self, names: Iterable[str]) -> dict[str, CrawlerLike]:
        result: dict[str, CrawlerLike] = {}
        for name in names:
            try:
                crawler = await self.get(name)
            except Exception:
                logger.exception("crawler construction failed", name=name)
                crawler = None
            if crawler is not None:
                result[name] = crawler
        return result

    async def get_actor(self, name: str) -> ActorCrawler | ActorSourceProvider | None:
        """内置演员爬虫与插件演员 provider 共用一份实例缓存; 分派只在此处."""
        cached = self._actor_instances.get(name)
        if cached is not None:
            return cached

        cls = actor_registry.get(name)
        if cls is not None:
            site_config = self._site_configs.get(name)
            client = self._http.for_source(name, site_config)
            if cls is GFriendsActorCrawler:
                instance: ActorCrawler = GFriendsActorCrawler(
                    client=client,
                    config=site_config,
                    data_dir=self._data_dir,
                    repo_url=self._gfriends_repo,
                )
            else:
                instance = cls(client=client, config=site_config)
            self._actor_instances[name] = instance
            return instance

        manager = self._plugin_manager
        if manager is None or not manager.has_actor_plugin(name):
            logger.error("actor crawler not registered", name=name)
            return None
        return await self._get_actor_plugin(manager, name)

    async def _get_actor_plugin(self, manager: PluginManager, name: str) -> ActorSourceProvider | None:
        # 插件禁用返回 None; data_dir 缺失抛 RuntimeError.
        config = self._plugin_configs.get(name, PluginConfig())
        if not config.enabled:
            logger.info("actor source plugin disabled", source=name)
            return None
        if self._data_dir is None:
            raise RuntimeError("data_dir is required for actor source plugins")
        plugin_dir = self._data_dir / "plugins" / name
        plugin_dir.mkdir(parents=True, exist_ok=True)
        provider = manager.build_actor_provider(
            name,
            context=PluginContext(
                source_id=name,
                http_client=self._http,
                web_client=self._http.web_client,
                data_dir=plugin_dir,
            ),
            config=config,
        )
        adapter = _PluginActorProviderAdapter(provider)
        self._actor_instances[name] = adapter
        return adapter

    async def get_actor_crawlers(self, names: Iterable[str]) -> dict[str, ActorFetcher]:
        result: dict[str, ActorFetcher] = {}
        for name in names:
            try:
                crawler = await self.get_actor(name)
            except Exception:
                logger.exception("actor crawler construction failed", name=name)
                crawler = None
            if crawler is not None:
                result[name] = crawler
        return result

    def face_detector_builder(self) -> DetectorBuilder:
        """宿主侧插件检测器构建回调 (注入 media.crop 的解析口, media 层不接触插件管理器).

        实例缓存随工厂生命周期重建 (安装/卸载/重载与配置热重载都会换新工厂).
        """
        return self._resolve_face_detector

    def _resolve_face_detector(self, detector_id: str) -> FaceDetector | None:
        """按 id 构建 FACE_DETECTOR 插件检测器实例; 未注册 / 未声明该扩展 / 已禁用 → None."""
        manager = self._plugin_manager
        if manager is None:
            return None
        plugin = manager.extension_instances(ExtensionKind.FACE_DETECTOR).get(detector_id)
        if plugin is None or not isinstance(plugin, FaceDetectorExtension):
            return None
        config = self._plugin_configs.get(detector_id, PluginConfig())
        if not config.enabled:
            return None
        cached = self._detector_instances.get(detector_id)
        if cached is not None:
            return cached
        if self._data_dir is None:
            return None
        plugin_dir = self._data_dir / "plugins" / detector_id
        plugin_dir.mkdir(parents=True, exist_ok=True)
        typed_config = manager.validate_plugin_config(detector_id, config)
        provider = plugin.build_detector(
            PluginContext(
                source_id=detector_id,
                http_client=self._http,
                web_client=self._http.web_client,
                data_dir=plugin_dir,
            ),
            typed_config,
        )
        detector = provider.create()
        self._detector_instances[detector_id] = detector
        return detector

    def organize_strategy_builder(self) -> Callable[[str], OrganizeStrategyProvider | None]:
        """宿主侧插件整理策略构建回调 (注入 handlers/file.py 的解析口, handlers 层不接触插件管理器).

        provider 实例缓存随工厂生命周期重建 (安装/卸载/重载与配置热重载都会换新工厂);
        未注册 / 未声明该扩展 / 已禁用 → None, 由宿主按失效语义交还默认流程.
        """
        return self._resolve_organize_strategy

    def _resolve_organize_strategy(self, strategy_id: str) -> OrganizeStrategyProvider | None:
        """按 id 构建 ORGANIZE_STRATEGY 插件 provider; 未注册 / 未声明该扩展 / 已禁用 → None."""
        manager = self._plugin_manager
        if manager is None:
            return None
        plugin = manager.extension_instances(ExtensionKind.ORGANIZE_STRATEGY).get(strategy_id)
        if plugin is None or not isinstance(plugin, OrganizeStrategyExtension):
            return None
        config = self._plugin_configs.get(strategy_id, PluginConfig())
        if not config.enabled:
            return None
        cached = self._strategy_instances.get(strategy_id)
        if cached is not None:
            return cached
        if self._data_dir is None:
            return None
        plugin_dir = self._data_dir / "plugins" / strategy_id
        plugin_dir.mkdir(parents=True, exist_ok=True)
        typed_config = manager.validate_plugin_config(strategy_id, config)
        provider = plugin.build_strategy(
            PluginContext(
                source_id=strategy_id,
                http_client=self._http,
                web_client=self._http.web_client,
                data_dir=plugin_dir,
            ),
            typed_config,
        )
        self._strategy_instances[strategy_id] = provider
        return provider

    def watermark_style_names(self) -> tuple[str, ...]:
        """插件声明的样式名清单 (发现期 style_names 并集, 排序稳定); 供样式枚举端点."""
        owners = self._style_owners
        if owners is None:
            owners = self._build_style_owners()
            self._style_owners = owners
        return tuple(sorted(owners))

    def watermark_style_builder(self) -> StyleStampBuilder:
        """宿主侧插件样式解析回调 (注入 media.watermarks 查找链第 3 级, media 层不接触插件管理器).

        样式归属表与 provider 实例缓存随工厂生命周期重建 (安装/卸载/重载与配置热重载都会换新工厂).
        """
        return self._resolve_watermark_style

    def _resolve_watermark_style(self, style: str) -> StyleStampSource | None:
        """按发现期声明的 style_names 解析样式 → 已启用插件的供图源; 未注册 / 已禁用 → None.

        解析与实例构建参照 ``_resolve_face_detector``: 样式名 → 插件 id 走声明集合, provider
        按插件 id 缓存, 供图失败由 media 层按回退契约处理.
        """
        owners = self._style_owners
        if owners is None:
            owners = self._build_style_owners()
            self._style_owners = owners
        plugin_id = owners.get(style)
        if plugin_id is None:
            return None
        config = self._plugin_configs.get(plugin_id, PluginConfig())
        if not config.enabled:
            return None
        cached = self._style_instances.get(plugin_id)
        if cached is not None:
            return cached
        manager = self._plugin_manager
        if manager is None or self._data_dir is None:
            return None
        plugin = manager.extension_instances(ExtensionKind.WATERMARK_STYLE).get(plugin_id)
        if plugin is None or not isinstance(plugin, WatermarkStyleExtension):
            return None
        plugin_dir = self._data_dir / "plugins" / plugin_id
        plugin_dir.mkdir(parents=True, exist_ok=True)
        typed_config = manager.validate_plugin_config(plugin_id, config)
        provider = plugin.build_styles(
            PluginContext(
                source_id=plugin_id,
                http_client=self._http,
                web_client=self._http.web_client,
                data_dir=plugin_dir,
            ),
            typed_config,
        )
        self._warn_undeclared_styles(plugin_id, provider)
        self._style_instances[plugin_id] = provider
        return provider

    def _build_style_owners(self) -> dict[str, str]:
        """样式名 → 插件 id 映射 (发现期已查重, 同名不可能跨插件重复)."""
        manager = self._plugin_manager
        owners: dict[str, str] = {}
        if manager is not None:
            for plugin_id in sorted(manager.extension_ids(ExtensionKind.WATERMARK_STYLE)):
                extension = manager.extension(plugin_id, ExtensionKind.WATERMARK_STYLE)
                if extension is not None:
                    for name in extension.style_names:
                        owners[name] = plugin_id
        return owners

    def _warn_undeclared_styles(self, plugin_id: str, provider: WatermarkStyleProvider) -> None:
        """provider.styles() 运行期返回超出声明集合的名字 → warning 忽略 (宿主按声明集合解析)."""
        manager = self._plugin_manager
        declared: tuple[str, ...] = ()
        if manager is not None:
            extension = manager.extension(plugin_id, ExtensionKind.WATERMARK_STYLE)
            declared = extension.style_names if extension is not None else ()
        extra = sorted(set(provider.styles()) - set(declared))
        if extra:
            logger.warning("plugin watermark styles not declared, ignored", plugin=plugin_id, styles=extra)

    def placeholder_specs(self) -> Mapping[str, PluginPlaceholder]:
        """已启用插件贡献的占位符注册表 (设计 §4.5): 随工厂生命周期重建, provider 构建失败记 warning 后跳过.

        organize 层不接触插件管理器: 渲染/校验/schema 派生三处由调用层把这份映射传下去.
        """
        specs = self._placeholder_specs
        if specs is None:
            specs = self._build_placeholder_specs()
            self._placeholder_specs = specs
        return specs

    def _build_placeholder_specs(self) -> dict[str, PluginPlaceholder]:
        """按发现期声明的 placeholder_names 收敛各插件的 PlaceholderSpec (超出声明的名字 warning 忽略)."""
        manager = self._plugin_manager
        specs: dict[str, PluginPlaceholder] = {}
        if manager is None or self._data_dir is None:
            return specs
        for plugin_id in sorted(manager.extension_ids(ExtensionKind.TEMPLATE_PLACEHOLDER)):
            config = self._plugin_configs.get(plugin_id, PluginConfig())
            if not config.enabled:
                continue
            extension = manager.extension(plugin_id, ExtensionKind.TEMPLATE_PLACEHOLDER)
            declared = set(extension.placeholder_names) if extension is not None else set()
            try:
                plugin = manager.extension_instances(ExtensionKind.TEMPLATE_PLACEHOLDER).get(plugin_id)
                if plugin is None or not isinstance(plugin, TemplatePlaceholderExtension):
                    continue
                typed_config = manager.validate_plugin_config(plugin_id, config)
                plugin_dir = self._data_dir / "plugins" / plugin_id
                plugin_dir.mkdir(parents=True, exist_ok=True)
                provider: TemplatePlaceholderProvider = plugin.build_placeholders(
                    PluginContext(
                        source_id=plugin_id,
                        http_client=self._http,
                        web_client=self._http.web_client,
                        data_dir=plugin_dir,
                    ),
                    typed_config,
                )
            except Exception as e:
                logger.warning("plugin placeholder provider build failed, skipped", plugin=plugin_id, error=str(e))
                continue
            specs.update(_collect_placeholder_specs(plugin_id, provider, declared))
        return specs


def _collect_placeholder_specs(
    plugin_id: str,
    provider: TemplatePlaceholderProvider,
    declared: set[str],
) -> list[tuple[str, PluginPlaceholder]]:
    """收敛 provider 的运行期贡献: ``placeholders()`` 与逐 spec 读取的异常降级, 不中断注册表构建.

    单个 spec 异常跳过该 spec (构建失败已按插件级跳过, 迭代同待遇); 迭代中途异常放弃该插件
    剩余贡献, 已收的 spec 保留. 超出发现期声明集合的名字 warning 忽略.
    """
    try:
        iterator = iter(provider.placeholders())
    except Exception as e:
        logger.warning("plugin placeholders unavailable, skipped", plugin=plugin_id, error=str(e))
        return []
    collected: list[tuple[str, PluginPlaceholder]] = []
    while True:
        try:
            spec = next(iterator)
        except StopIteration:
            return collected
        except Exception as e:
            logger.warning("plugin placeholders iteration failed, remaining skipped", plugin=plugin_id, error=str(e))
            return collected
        try:
            name = spec.name
            if name not in declared:
                logger.warning("plugin placeholders not declared, ignored", plugin=plugin_id, names=[name])
                continue
            collected.append((name, _to_plugin_placeholder(spec)))
        except Exception as e:
            logger.warning("plugin placeholder spec unreadable, skipped", plugin=plugin_id, error=str(e))


def _to_plugin_placeholder(spec: PlaceholderSpec) -> PluginPlaceholder:
    """SDK 占位符契约 → organize 层结构面 (organize 不依赖 plugins 层)."""
    return PluginPlaceholder(description=spec.description, clip=spec.clip, value=spec.value)
