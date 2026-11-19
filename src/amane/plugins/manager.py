"""Plugin discovery, source catalog, and configuration validation."""

from __future__ import annotations

import copy
import logging
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel

from ..config.manager import HotSettings
from ..crawlers.site_roles import FILM_METADATA_SITES, builtin_descriptors
from ..enums import BUILTIN_FACE_DETECTOR, MetadataField, SiteName
from .api import (
    ActorSourcePlugin,
    ActorSourceProvider,
    FilmSourcePlugin,
    FilmSourceProvider,
    InstalledPlugin,
    PlaybackPlugin,
    PlaybackProvider,
    PluginContext,
    PosterSourcePlugin,
    PosterSourceProvider,
)
from .models import (
    ExtensionDescriptor,
    ExtensionKind,
    PluginConfig,
    PluginOrigin,
    SourceCapability,
    SourceDescriptor,
    SourceTrait,
    is_external_source_id,
    validate_external_source_id,
)
from .packaging import (
    load_plugin,
    module_name,
    plugin_entry,
    purge_imported_plugin_modules,
    sources_root,
)

logger = logging.getLogger(__name__)

_KNOWN_TRAITS: frozenset[str] = frozenset(trait.value for trait in SourceTrait)
_KNOWN_EXTENSION_KINDS: frozenset[str] = frozenset(kind.value for kind in ExtensionKind)


def _drop_unknown_extension_kinds(
    plugin_id: str, extensions: tuple[ExtensionDescriptor, ...]
) -> tuple[ExtensionDescriptor, ...]:
    """未知 kind 降级为 warning 忽略: 插件可能针对更新的宿主声明了本版本还不认识的扩展."""
    unknown = sorted({extension.kind for extension in extensions} - _KNOWN_EXTENSION_KINDS)
    if unknown:
        logger.warning("unknown extension kinds ignored", extra={"plugin": plugin_id, "kinds": unknown})
    return tuple(extension for extension in extensions if extension.kind in _KNOWN_EXTENSION_KINDS)


class PluginLoadFailure(BaseModel):
    """A plugin drop-in that could not be loaded."""

    name: str
    value: str
    error: str


class PluginManager:
    """Catalog of built-in film sources and discovered drop-ins.

    The catalog is replaced in-process on install, uninstall, or reload. Builtin
    crawlers stay in the in-tree registry; only drop-ins under ``plugins/sources`` change.
    """

    def __init__(
        self,
        plugins: dict[str, InstalledPlugin],
        failures: list[PluginLoadFailure],
        origins: dict[str, PluginOrigin] | None = None,
        extensions: dict[str, tuple[ExtensionDescriptor, ...]] | None = None,
    ):
        self._plugins = plugins
        self._failures = failures
        self._origins = origins or {}
        # discover 显式传入已降级 (未知 kind 忽略) 的扩展表; 直接构造 (测试/精简组装) 从实例派生.
        self._extensions = (
            extensions
            if extensions is not None
            else {pid: _drop_unknown_extension_kinds(pid, plugin.extensions()) for pid, plugin in plugins.items()}
        )
        self._descriptors = self._build_descriptors(plugins)

    @classmethod
    def discover(cls, data_dir: Path) -> PluginManager:
        """Discover third-party source plugins from ``{data_dir}/plugins/sources``."""
        purge_imported_plugin_modules()

        plugins: dict[str, InstalledPlugin] = {}
        origins: dict[str, PluginOrigin] = {}
        extensions: dict[str, tuple[ExtensionDescriptor, ...]] = {}
        failures: list[PluginLoadFailure] = []
        # WATERMARK_STYLE 样式名 → 首个声明它的插件 id: 样式名全局唯一, 冲突在发现期拒绝.
        claimed_styles: dict[str, str] = {}
        # TEMPLATE_PLACEHOLDER 占位符名 → 首个声明它的插件 id: 占位符名全局唯一, 冲突在发现期拒绝.
        claimed_placeholders: dict[str, str] = {}
        builtin_ids = {str(site) for site in FILM_METADATA_SITES}
        root = sources_root(data_dir)
        root.mkdir(parents=True, exist_ok=True)

        for child in sorted(path for path in root.iterdir() if path.is_dir() and not path.name.startswith(".")):
            entry = plugin_entry(child)
            try:
                plugin_id = child.name
                validate_external_source_id(plugin_id)
                if not entry.is_file():
                    raise FileNotFoundError(f"missing {entry.name}")
                loaded = load_plugin(plugin_id, child)
                plugin, descriptor = loaded.plugin, loaded.descriptor
                extensions[plugin_id] = _drop_unknown_extension_kinds(plugin_id, loaded.extensions)
                ext_ids = {extension.id for extension in extensions[plugin_id]}
                if ext_ids and ext_ids != {plugin_id}:
                    raise ValueError(f"extension ids {sorted(ext_ids)!r} do not match directory name {plugin_id!r}")
                known_kinds = [extension.kind for extension in extensions[plugin_id]]
                if len(known_kinds) != len(set(known_kinds)):
                    raise ValueError(f"extension kind declared more than once: {known_kinds!r}")
                unknown_traits = (
                    sorted(trait for trait in descriptor.traits if trait not in _KNOWN_TRAITS) if descriptor else []
                )
                if unknown_traits:
                    # 未知取值降级为忽略: 插件可能针对更新的宿主声明了本版本还不认识的 trait.
                    logger.warning(
                        "unknown source traits ignored",
                        extra={"plugin": plugin_id, "traits": unknown_traits},
                    )
                if descriptor is not None and descriptor.id != plugin_id:
                    raise ValueError(f"descriptor id {descriptor.id!r} does not match directory name {plugin_id!r}")
                if descriptor is not None and (descriptor.id in builtin_ids or descriptor.id in plugins):
                    raise ValueError(f"source id {descriptor.id!r} is already registered")
                if plugin_id in plugins:
                    raise ValueError(f"plugin id {plugin_id!r} is already registered")
                style_extension = next(
                    (
                        extension
                        for extension in extensions[plugin_id]
                        if extension.kind == ExtensionKind.WATERMARK_STYLE.value
                    ),
                    None,
                )
                style_names = style_extension.style_names if style_extension else ()
                placeholder_extension = next(
                    (
                        extension
                        for extension in extensions[plugin_id]
                        if extension.kind == ExtensionKind.TEMPLATE_PLACEHOLDER.value
                    ),
                    None,
                )
                placeholder_names = placeholder_extension.placeholder_names if placeholder_extension else ()
                # 全部声明表先整批校验、再统一落表 (all-or-nothing): 插件可能同时声明多张表
                # (样式 + 占位符), 任一表冲突失败时, 本插件已校验的**其它表**声明同样不得残留 ——
                # 失败插件的声明为空, 残留会误伤后续无关插件.
                conflict = next((name for name in style_names if name in claimed_styles), None)
                if conflict is not None:
                    raise ValueError(
                        f"watermark style {conflict!r} is already contributed by plugin {claimed_styles[conflict]!r}"
                    )
                conflict = next((name for name in placeholder_names if name in claimed_placeholders), None)
                if conflict is not None:
                    raise ValueError(
                        f"template placeholder {conflict!r} is already contributed by plugin "
                        f"{claimed_placeholders[conflict]!r}"
                    )
                claimed_styles.update(dict.fromkeys(style_names, plugin_id))
                claimed_placeholders.update(dict.fromkeys(placeholder_names, plugin_id))
                plugins[plugin_id] = plugin
                origins[plugin_id] = PluginOrigin(plugin_id=plugin_id, path=str(child), module=module_name(plugin_id))
            except Exception as exc:
                failure = PluginLoadFailure(name=child.name, value=str(entry), error=str(exc))
                failures.append(failure)
                logger.exception("source plugin load failed", extra={"plugin": child.name})

        return cls(plugins, failures, origins, extensions)

    @property
    def failures(self) -> tuple[PluginLoadFailure, ...]:
        return tuple(self._failures)

    def get(self, source_id: str) -> InstalledPlugin | None:
        return self._plugins.get(source_id)

    def has_plugin(self, plugin_id: str) -> bool:
        return plugin_id in self._plugins

    def has_film_plugin(self, plugin_id: str) -> bool:
        plugin = self._plugins.get(plugin_id)
        descriptor = self.descriptor(plugin_id)
        return (
            isinstance(plugin, FilmSourcePlugin)
            and descriptor is not None
            and descriptor.supports(SourceCapability.FILM_METADATA)
        )

    def has_playback_plugin(self, plugin_id: str) -> bool:
        plugin = self._plugins.get(plugin_id)
        descriptor = self.descriptor(plugin_id)
        return (
            isinstance(plugin, PlaybackPlugin)
            and descriptor is not None
            and descriptor.supports(SourceCapability.PLAYBACK)
        )

    def has_actor_plugin(self, plugin_id: str) -> bool:
        plugin = self._plugins.get(plugin_id)
        descriptor = self.descriptor(plugin_id)
        return (
            isinstance(plugin, ActorSourcePlugin)
            and descriptor is not None
            and (
                descriptor.supports(SourceCapability.ACTOR_PROFILE) or descriptor.supports(SourceCapability.ACTOR_IMAGE)
            )
        )

    def has_poster_plugin(self, plugin_id: str) -> bool:
        plugin = self._plugins.get(plugin_id)
        descriptor = self.descriptor(plugin_id)
        return (
            isinstance(plugin, PosterSourcePlugin)
            and descriptor is not None
            and descriptor.supports(SourceCapability.POSTER_SOURCE)
        )

    def origin(self, plugin_id: str) -> PluginOrigin | None:
        return self._origins.get(plugin_id)

    def origins(self) -> tuple[PluginOrigin, ...]:
        return tuple(self._origins.values())

    def plugin_ids(self) -> frozenset[str]:
        return frozenset(self._plugins)

    def descriptors(self) -> tuple[SourceDescriptor, ...]:
        return self._descriptors

    def plugin_descriptors(self) -> tuple[SourceDescriptor, ...]:
        """Return descriptors owned by discovered external plugins."""
        return tuple(descriptor for descriptor in self._descriptors if descriptor.id in self._plugins)

    def descriptor(self, source_id: str) -> SourceDescriptor | None:
        return next((item for item in self._descriptors if item.id == source_id), None)

    def extensions(self, plugin_id: str) -> tuple[ExtensionDescriptor, ...]:
        """Return the extension descriptors contributed by one plugin (未知 kind 已被忽略)."""
        return self._extensions.get(plugin_id, ())

    def extension(self, plugin_id: str, kind: ExtensionKind) -> ExtensionDescriptor | None:
        """Return the plugin's extension descriptor for one kind; 未声明 → ``None``."""
        return next((item for item in self.extensions(plugin_id) if item.kind == kind.value), None)

    def extension_ids(self, kind: ExtensionKind) -> frozenset[str]:
        """Return plugin ids that declare one extension kind (启用与否由调用方按配置过滤)."""
        return frozenset(
            plugin_id for plugin_id, items in self._extensions.items() if any(item.kind == kind.value for item in items)
        )

    def extension_instances(self, kind: ExtensionKind) -> dict[str, InstalledPlugin]:
        """Return plugin instances declaring one kind (含禁用插件; 调用方按配置跳过)."""
        return {plugin_id: self._plugins[plugin_id] for plugin_id in self.extension_ids(kind)}

    def plugin_config_schema(self, plugin_id: str) -> dict[str, object]:
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            raise KeyError(plugin_id)
        return plugin.configuration_model().model_json_schema()

    def validate_plugin_config(self, plugin_id: str, config: PluginConfig) -> BaseModel:
        plugin = self._plugins.get(plugin_id)
        if plugin is None:
            raise KeyError(plugin_id)
        return plugin.configuration_model().model_validate(config.config)

    def _enabled_plugin_ids(self, hot: HotSettings) -> frozenset[str]:
        """启用插件 id 集合: ``hot.plugins`` 未列条目的插件视为启用 (PluginConfig 缺省 enabled=True)."""
        return frozenset(plugin_id for plugin_id in self._plugins if hot.plugins.get(plugin_id, PluginConfig()).enabled)

    def augment_config_schema(self, schema: dict[str, object], *, hot: HotSettings) -> dict[str, object]:
        """Add discovered source IDs to the static HotSettings schema.

        enum 只含内置缺省值与**已启用**插件的贡献 (设计 §4.7): 启用态按 ``hot.plugins`` 与
        本目录计算, 未列条目视为启用.
        """
        out = copy.deepcopy(schema)
        defs = out.get("$defs")
        if not isinstance(defs, dict):
            return out
        enabled = self._enabled_plugin_ids(hot)

        # face_detector enum: 内置 yunet + 已启用插件的 FACE_DETECTOR 扩展 id.
        metadata = defs.get("MetadataConfig")
        if isinstance(metadata, dict):
            properties = metadata.get("properties")
            if isinstance(properties, dict):
                field = properties.get("face_detector")
                if isinstance(field, dict):
                    field["enum"] = [
                        BUILTIN_FACE_DETECTOR,
                        *sorted(enabled & self.extension_ids(ExtensionKind.FACE_DETECTOR)),
                    ]

        # 整理策略 enum: 空串 (内置默认) + 已启用插件的 ORGANIZE_STRATEGY 扩展 id.
        organize = defs.get("OrganizeCommonConfig")
        if isinstance(organize, dict):
            organize_properties = organize.get("properties")
            if isinstance(organize_properties, dict):
                field = organize_properties.get("strategy")
                if isinstance(field, dict):
                    field["enum"] = ["", *sorted(enabled & self.extension_ids(ExtensionKind.ORGANIZE_STRATEGY))]

        # 演员站点 enum: 内置演员站 + 已启用且声明对应能力的插件 id.
        actor = defs.get("ActorScrapingConfig")
        if isinstance(actor, dict):
            actor_properties = actor.get("properties")
            if isinstance(actor_properties, dict):
                for field_name, capability in (
                    ("profile_sites", SourceCapability.ACTOR_PROFILE),
                    ("image_sites", SourceCapability.ACTOR_IMAGE),
                ):
                    field = actor_properties.get(field_name)
                    if not isinstance(field, dict):
                        continue
                    items = field.get("items")
                    if not isinstance(items, dict) or not isinstance(items.get("enum"), list):
                        continue
                    declared: list[object] = items["enum"]
                    capable = {
                        descriptor.id
                        for descriptor in self.descriptors()
                        if descriptor.supports(capability) and descriptor.id in enabled
                    }
                    items["enum"] = [*declared, *sorted(capable - set(declared))]

        scraping = defs.get("ScrapingConfig")
        if not isinstance(scraping, dict):
            return out
        properties = scraping.get("properties")
        if not isinstance(properties, dict):
            return out

        # 字段链 enum: FILM_METADATA 与 POSTER_SOURCE 来源合一 (海报 id 合法出现在
        # content_routes 与 poster_urls 链上, 细粒度限制由 validate_hot_settings 承接, 设计 §4.2);
        # 内置来源恒在, 插件贡献只含已启用 id.
        source_ids = [
            descriptor.id
            for descriptor in self.descriptors()
            if (
                descriptor.supports(SourceCapability.FILM_METADATA)
                or descriptor.supports(SourceCapability.POSTER_SOURCE)
            )
            and (descriptor.id not in self._plugins or descriptor.id in enabled)
        ]
        for field_name in ("content_routes", "field_priority", "field_blacklist"):
            field = properties.get(field_name)
            if not isinstance(field, dict):
                continue
            additional = field.get("additionalProperties")
            if not isinstance(additional, dict):
                continue
            items = additional.get("items")
            if not isinstance(items, dict):
                continue
            items["enum"] = source_ids
        return out

    def validate_hot_settings(
        self,
        hot: HotSettings,
        *,
        require_available: bool = True,
        strict_reference_checks: bool = False,
        written_site_config_keys: Sequence[str] | None = None,
    ) -> None:
        """Validate routes and plugin configs against the session source catalog.

        Disabled plugins may remain in routes; Factory skips them at scrape time.
        Missing namespaced third-party IDs are warnings when ``require_available`` is false.
        ``strict_reference_checks`` 只约束新增引用 (face_detector / site_config 插件 id 键 等):
        用户显式写入路径传 True (引用不存在或已禁用 → ValueError → 422); 生命周期路径缺省 False
        (warning 容忍); 运行期失效按各扩展点降级契约回退.

        ``written_site_config_keys`` 是本次请求实际写入的 ``scraping.site_config`` 键集合:
        site_config 插件 id 键的存在性/启用性 strict 校验只针对该集合 —— 历史残留键
        (插件卸载后留在配置里的) 不阻塞与该插件无关的写入. 缺省为 ``None`` = 全量校验
        (生命周期路径: 残留键只记 warning).
        """
        self._validate_face_detector_reference(hot, strict=strict_reference_checks)
        self._validate_actor_site_references(hot, strict=strict_reference_checks)
        self._validate_strategy_reference(hot, strict=strict_reference_checks)
        self._validate_site_config_references(
            hot,
            strict=strict_reference_checks,
            written_keys=written_site_config_keys,
        )
        known = {descriptor.id: descriptor for descriptor in self.descriptors()}
        for content_type, route in hot.scraping.content_routes.items():
            field = f"scraping.content_routes.{content_type}"
            for source_id in route:
                descriptor = self._descriptor_for_route(
                    str(source_id), known, require_available=require_available, field=field
                )
                if descriptor is None:
                    continue
                if not (
                    descriptor.supports(SourceCapability.FILM_METADATA)
                    or descriptor.supports(SourceCapability.POSTER_SOURCE)
                ):
                    raise ValueError(f"source {source_id!r} cannot provide film metadata or poster URLs")
                if descriptor.content_types and content_type not in descriptor.content_types:
                    raise ValueError(f"source {source_id!r} does not support content type {content_type!r}")
                self._check_poster_enabled(descriptor, str(source_id), hot, field=field)

        for prefix, mapping in (
            ("scraping.field_priority", hot.scraping.field_priority),
            ("scraping.field_blacklist", hot.scraping.field_blacklist),
        ):
            for meta_field, sources in mapping.items():
                field = f"{prefix}.{meta_field}"
                for source_id in sources:
                    descriptor = self._descriptor_for_route(
                        str(source_id), known, require_available=require_available, field=field
                    )
                    if descriptor is None:
                        continue
                    if self._is_poster_only(descriptor):
                        # 海报源只提供 poster_urls: 其它字段链 → ValueError (设计 §4.2 校验面).
                        if meta_field != MetadataField.POSTER_URLS:
                            raise ValueError(
                                f"poster source {source_id!r} cannot provide metadata field {meta_field!r}"
                            )
                        self._check_poster_enabled(descriptor, str(source_id), hot, field=field)
                        continue
                    if not descriptor.supports(SourceCapability.FILM_METADATA):
                        raise ValueError(f"source {source_id!r} cannot provide film metadata")
                    if descriptor.metadata_fields and meta_field not in descriptor.metadata_fields:
                        raise ValueError(f"source {source_id!r} does not provide metadata field {meta_field!r}")

        for plugin_id, config in hot.plugins.items():
            if not is_external_source_id(plugin_id):
                raise ValueError(f"plugin configuration key must be a namespaced source id: {plugin_id!r}")
            if plugin_id not in self._plugins:
                if require_available:
                    raise ValueError(f"configuration exists for unavailable plugin {plugin_id!r}")
                continue
            if config.enabled:
                self.validate_plugin_config(plugin_id, config)

    def _validate_face_detector_reference(self, hot: HotSettings, *, strict: bool) -> None:
        """face_detector 引用校验 (P4 设计 §4.7): 只看 ``metadata.face_detector``, 内置 yunet 恒合法.

        插件未注册 (或未声明 FACE_DETECTOR 扩展) / 已禁用: strict (用户显式写入) → ValueError;
        生命周期路径 → warning 容忍, 运行期由 crop 层降级契约回退 RIGHT.
        """
        detector_id = hot.metadata.face_detector
        if detector_id == BUILTIN_FACE_DETECTOR:
            return
        if detector_id not in self.extension_ids(ExtensionKind.FACE_DETECTOR):
            if strict:
                raise ValueError(f"face_detector references unavailable face detector {detector_id!r}")
            logger.warning("face detector %s unavailable in configuration", detector_id)
            return
        if not hot.plugins.get(detector_id, PluginConfig()).enabled:
            if strict:
                raise ValueError(f"face_detector references disabled face detector {detector_id!r}")
            logger.warning("face detector %s disabled in configuration", detector_id)

    def _validate_actor_site_references(self, hot: HotSettings, *, strict: bool) -> None:
        """演员站点引用校验 (P4 设计 §4.7): 内置站名解析期已按静态集合校验, 这里只看 namespaced 插件 id.

        存在性按能力注册表判定 (声明了对应演员能力的插件才算可用, 同 face_detector 的扩展注册表口径);
        已禁用在场的插件同样违规. strict (用户显式写入) → ValueError (422 口径); 生命周期路径 →
        warning 容忍; 运行期失效由 handler 分类跳过 (不调度).
        """
        capability_sites: tuple[tuple[SourceCapability, Sequence[str], str], ...] = (
            (SourceCapability.ACTOR_PROFILE, hot.actor_scraping.profile_sites, "actor_scraping.profile_sites"),
            (SourceCapability.ACTOR_IMAGE, hot.actor_scraping.image_sites, "actor_scraping.image_sites"),
        )
        for capability, sites, field in capability_sites:
            capable = {descriptor.id for descriptor in self.descriptors() if descriptor.supports(capability)}
            for site in sites:
                site_id = str(site)
                try:
                    SiteName(site_id)
                except ValueError:
                    pass
                else:
                    continue  # 内置名
                if site_id not in capable:
                    if strict:
                        raise ValueError(f"{field} references unavailable actor source plugin {site_id!r}")
                    logger.warning("actor site %s unavailable in configuration", site_id)
                    continue
                if not hot.plugins.get(site_id, PluginConfig()).enabled:
                    if strict:
                        raise ValueError(f"{field} references disabled actor source plugin {site_id!r}")
                    logger.warning("actor site %s disabled in configuration", site_id)

    def _validate_strategy_reference(self, hot: HotSettings, *, strict: bool) -> None:
        """整理策略引用校验 (P4 设计 §4.6/§4.7): 只看 ``common.strategy``, 空串 = 内置默认恒合法.

        插件未注册 (或未声明 ORGANIZE_STRATEGY 扩展) / 已禁用: strict (用户显式写入) → ValueError;
        生命周期路径 → warning 容忍. 库级覆盖存 config_overrides 表不经本校验, 运行期失效由
        handlers/file.py::_resolve_organize_placement 降级默认流程.
        """
        strategy_id = hot.common.strategy
        if not strategy_id:
            return
        if strategy_id not in self.extension_ids(ExtensionKind.ORGANIZE_STRATEGY):
            if strict:
                raise ValueError(f"organize.strategy references unavailable organize strategy plugin {strategy_id!r}")
            logger.warning("organize strategy %s unavailable in configuration", strategy_id)
            return
        if not hot.plugins.get(strategy_id, PluginConfig()).enabled:
            if strict:
                raise ValueError(f"organize.strategy references disabled organize strategy plugin {strategy_id!r}")
            logger.warning("organize strategy %s disabled in configuration", strategy_id)

    def _validate_site_config_references(
        self, hot: HotSettings, *, strict: bool, written_keys: Sequence[str] | None = None
    ) -> None:
        """site_config 插件 id 键的存在性/启用性校验 (P5 设计 §3.2): 只看 namespaced 插件 id, 内置 SiteName 键恒合法.

        strict 判定只针对本次请求实际写入的键 (``written_keys``): 插件卸载后残留的键不阻塞
        与该插件无关的写入; 显式写入未注册/已禁用插件 id 键则报错 (写入的是将要发起的抓取策略,
        指向已禁用插件无意义). 生命周期路径 (strict=False) 缺省全量校验, 失效引用只记 warning.

        运行期缺配置由工厂回退根客户端与 ``site_config=None``, 与无站点配置的插件一致.
        """
        checked = set(written_keys) if written_keys is not None else set(hot.scraping.site_config)
        for plugin_id in checked:
            if not is_external_source_id(plugin_id):
                continue  # 内置 SiteName 键 (补全校验器已收敛键域)
            if plugin_id not in self._plugins:
                if strict:
                    raise ValueError(f"scraping.site_config references unavailable source plugin {plugin_id!r}")
                logger.warning("site config %s unavailable in configuration", plugin_id)
                continue
            if not hot.plugins.get(plugin_id, PluginConfig()).enabled:
                if strict:
                    raise ValueError(f"scraping.site_config references disabled source plugin {plugin_id!r}")
                logger.warning("site config %s disabled in configuration", plugin_id)

    @staticmethod
    def _is_poster_only(descriptor: SourceDescriptor) -> bool:
        """仅声明 POSTER_SOURCE 的来源: 字段链限制按海报源判定; 同时声明 FILM_METADATA 的来源按影片源判定."""
        return descriptor.supports(SourceCapability.POSTER_SOURCE) and not descriptor.supports(
            SourceCapability.FILM_METADATA
        )

    def _check_poster_enabled(
        self, descriptor: SourceDescriptor, source_id: str, hot: HotSettings, *, field: str
    ) -> None:
        """海报源引用的启用性提示 (P4 设计 §4.7 字段链豁免).

        禁用的海报源可留在路由与字段链上 (与影片源禁用语义一致): 仅记 warning, 不参与
        ``strict_reference_checks`` 机制; 运行期由工厂按禁用跳过 (来源不在 crawlers 中即不调度).
        存在性同样沿用字段链引用的既有语义 (``_descriptor_for_route``).
        """
        if not self._is_poster_only(descriptor) or hot.plugins.get(source_id, PluginConfig()).enabled:
            return
        logger.warning(
            "poster source %s disabled in configuration", source_id, extra={"source": source_id, "field": field}
        )

    @staticmethod
    def _descriptor_for_route(
        source_id: str,
        known: dict[str, SourceDescriptor],
        *,
        require_available: bool,
        field: str,
    ) -> SourceDescriptor | None:
        descriptor = known.get(source_id)
        if descriptor is not None:
            return descriptor
        if not require_available and is_external_source_id(source_id):
            logger.warning("source plugin unavailable in configuration", extra={"source": source_id, "field": field})
            return None
        raise ValueError(f"{field} references unavailable source {source_id!r}")

    def build_plugin_provider(
        self,
        plugin_id: str,
        *,
        context: PluginContext,
        config: PluginConfig,
    ) -> FilmSourceProvider:
        plugin = self._plugins.get(plugin_id)
        if plugin is None or not isinstance(plugin, FilmSourcePlugin):
            raise KeyError(plugin_id)
        typed_config = self.validate_plugin_config(plugin_id, config)
        provider = plugin.build(context, typed_config)
        if not isinstance(provider, FilmSourceProvider):
            raise TypeError("plugin build() must return a FilmSourceProvider")
        return provider

    def build_playback_provider(
        self,
        plugin_id: str,
        *,
        context: PluginContext,
        config: PluginConfig,
    ) -> PlaybackProvider:
        plugin = self._plugins.get(plugin_id)
        if plugin is None or not isinstance(plugin, PlaybackPlugin):
            raise KeyError(plugin_id)
        typed_config = self.validate_plugin_config(plugin_id, config)
        provider = plugin.build_playback(context, typed_config)
        if not isinstance(provider, PlaybackProvider):
            raise TypeError("plugin build_playback() must return a PlaybackProvider")
        return provider

    def build_actor_provider(
        self,
        plugin_id: str,
        *,
        context: PluginContext,
        config: PluginConfig,
    ) -> ActorSourceProvider:
        plugin = self._plugins.get(plugin_id)
        if plugin is None or not isinstance(plugin, ActorSourcePlugin):
            raise KeyError(plugin_id)
        typed_config = self.validate_plugin_config(plugin_id, config)
        provider = plugin.build_actor(context, typed_config)
        if not isinstance(provider, ActorSourceProvider):
            raise TypeError("plugin build_actor() must return an ActorSourceProvider")
        return provider

    def build_poster_provider(
        self,
        plugin_id: str,
        *,
        context: PluginContext,
        config: PluginConfig,
    ) -> PosterSourceProvider:
        plugin = self._plugins.get(plugin_id)
        if plugin is None or not isinstance(plugin, PosterSourcePlugin):
            raise KeyError(plugin_id)
        typed_config = self.validate_plugin_config(plugin_id, config)
        provider = plugin.build_poster(context, typed_config)
        if not isinstance(provider, PosterSourceProvider):
            raise TypeError("plugin build_poster() must return a PosterSourceProvider")
        return provider

    @staticmethod
    def _build_descriptors(plugins: dict[str, InstalledPlugin]) -> tuple[SourceDescriptor, ...]:
        external = []
        for plugin in plugins.values():
            try:
                external.append(plugin.descriptor())
            except NotImplementedError:
                continue  # 仅扩展贡献的插件 (API v2): 无源描述符.
        return tuple(sorted([*builtin_descriptors(), *external], key=lambda item: item.id))
