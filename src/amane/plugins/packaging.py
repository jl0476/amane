"""Install, load, and remove on-disk source plugin trees."""

from __future__ import annotations

import importlib
import importlib.util
import io
import shutil
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from .api import (
    ActorSourcePlugin,
    FaceDetectorExtension,
    FilmSourcePlugin,
    InstalledPlugin,
    OrganizeStrategyExtension,
    PlaybackPlugin,
    PosterSourcePlugin,
    TemplatePlaceholderExtension,
    WatermarkStyleExtension,
    _ConfiguredPlugin,
)
from .models import (
    _SUPPORTED_API_VERSIONS,
    ExtensionDescriptor,
    ExtensionKind,
    SourceCapability,
    SourceDescriptor,
    validate_external_source_id,
)

PLUGIN_ENTRY = "plugin.py"
PLUGIN_CLASS_NAME = "Plugin"
SOURCES_DIRNAME = "sources"
EXT_MODULE_PREFIX = "amane_ext_"
MAX_ZIP_BYTES = 20 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
_SKIP_EXTRACT_DIRS = frozenset({"__macosx", ".ds_store"})

#: 扩展 kind ↔ 插件基类的双向映射: 描述符声明的 kind 必须有对应基类 (及 build 方法),
#: 基类子类必须声明对应 kind (build 方法存在但 kind 未声明也是装载错误).
_EXTENSION_BASES: dict[str, type[_ConfiguredPlugin]] = {
    ExtensionKind.ORGANIZE_STRATEGY: OrganizeStrategyExtension,
    ExtensionKind.TEMPLATE_PLACEHOLDER: TemplatePlaceholderExtension,
    ExtensionKind.WATERMARK_STYLE: WatermarkStyleExtension,
    ExtensionKind.FACE_DETECTOR: FaceDetectorExtension,
}

#: 源家族能力 ↔ 插件基类: 声明能力必须能构建对应 provider, 反之亦然 (actor 双能力共享同一基类).
_SOURCE_CAPABILITY_BASES: dict[str, type[_ConfiguredPlugin]] = {
    SourceCapability.FILM_METADATA: FilmSourcePlugin,
    SourceCapability.PLAYBACK: PlaybackPlugin,
    SourceCapability.ACTOR_PROFILE: ActorSourcePlugin,
    SourceCapability.ACTOR_IMAGE: ActorSourcePlugin,
    SourceCapability.POSTER_SOURCE: PosterSourcePlugin,
}

#: 基类 ↔ 其可声明的源能力 (类→声明方向按基类分组, actor 双能力不互相强制).
_SOURCE_BASE_CAPABILITIES: dict[type[_ConfiguredPlugin], frozenset[str]] = {
    FilmSourcePlugin: frozenset({SourceCapability.FILM_METADATA}),
    PlaybackPlugin: frozenset({SourceCapability.PLAYBACK}),
    ActorSourcePlugin: frozenset({SourceCapability.ACTOR_PROFILE, SourceCapability.ACTOR_IMAGE}),
    PosterSourcePlugin: frozenset({SourceCapability.POSTER_SOURCE}),
}

#: v1 契约不允许声明的源能力 (新契约对 "1" 插件不可见).
_V2_ONLY_CAPABILITIES = frozenset(
    {SourceCapability.ACTOR_PROFILE, SourceCapability.ACTOR_IMAGE, SourceCapability.POSTER_SOURCE}
)


@dataclass(frozen=True, slots=True)
class LoadedPlugin:
    """A plugin instance that passed the shared install / discover checks.

    ``descriptor`` 为 ``None`` 表示仅扩展贡献 (API v2); ``extensions`` 为空表示仅源贡献.
    """

    plugin: InstalledPlugin
    descriptor: SourceDescriptor | None
    extensions: tuple[ExtensionDescriptor, ...] = ()


def sources_root(data_dir: Path) -> Path:
    """Return ``{data_dir}/plugins/sources`` (plugin code trees)."""
    return data_dir / "plugins" / SOURCES_DIRNAME


def module_name(plugin_id: str) -> str:
    """Stable, unique sys.modules key for one source id (ids may contain '.' / '-')."""
    encoded = plugin_id.replace("_", "_u_").replace("-", "_h_").replace(".", "_d_")
    return f"{EXT_MODULE_PREFIX}{encoded}"


def plugin_entry(plugin_dir: Path) -> Path:
    return plugin_dir / PLUGIN_ENTRY


def purge_imported_plugin_modules() -> None:
    """Drop dynamically loaded plugin modules so the next discover() can reload them."""
    doomed = [name for name in sys.modules if name == "amane_ext" or name.startswith(EXT_MODULE_PREFIX)]
    for name in doomed:
        del sys.modules[name]
    importlib.invalidate_caches()
    sys.path_importer_cache.clear()


def load_plugin_module(plugin_id: str, directory: Path) -> ModuleType:
    """Load ``plugin.py`` as a package rooted at ``directory``."""
    entry = plugin_entry(directory)
    if not entry.is_file():
        raise FileNotFoundError(f"missing {PLUGIN_ENTRY}")
    name = module_name(plugin_id)
    spec = importlib.util.spec_from_file_location(name, entry, submodule_search_locations=[str(directory)])
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_plugin(module_id: str, directory: Path) -> LoadedPlugin:
    """Import ``plugin.py`` under ``module_id`` and validate the exported ``Plugin``.

    Install and discover share this check so a tree that installs successfully is
    never rejected on the next discovery. Directory-name and duplicate-id checks
    depend on the catalog and stay in ``PluginManager.discover``.
    """
    module = load_plugin_module(module_id, directory)
    plugin = _instantiate_plugin(module.__dict__.get(PLUGIN_CLASS_NAME))
    descriptor = _optional_descriptor(plugin)
    extensions = _declared_extensions(plugin)
    if descriptor is None and not extensions:
        raise ValueError(f"{PLUGIN_ENTRY} must contribute a source descriptor or extensions")
    _require_supported_api_versions(descriptor, extensions)
    _require_matching_capabilities(plugin, descriptor, extensions)
    if descriptor is not None:
        validate_external_source_id(descriptor.id)
    for extension in extensions:
        validate_external_source_id(extension.id)
    return LoadedPlugin(plugin=plugin, descriptor=descriptor, extensions=extensions)


def _optional_descriptor(plugin: _ConfiguredPlugin) -> SourceDescriptor | None:
    """``descriptor()`` 抛 ``NotImplementedError`` = 仅扩展贡献 (基类约定); 其余异常原样上抛."""
    try:
        return plugin.descriptor()
    except NotImplementedError:
        return None


def _declared_extensions(plugin: _ConfiguredPlugin) -> tuple[ExtensionDescriptor, ...]:
    declared = plugin.extensions()
    for extension in declared:
        if not isinstance(extension, ExtensionDescriptor):
            raise TypeError("extensions() must return ExtensionDescriptor instances")
    ids = {extension.id for extension in declared}
    if len(ids) > 1:
        raise ValueError("all extension descriptors of one plugin must share the plugin id")
    return declared


def _require_supported_api_versions(
    descriptor: SourceDescriptor | None, extensions: tuple[ExtensionDescriptor, ...]
) -> None:
    versions = {descriptor.api_version for descriptor in [descriptor] if descriptor is not None}
    versions.update(extension.api_version for extension in extensions)
    unsupported = sorted(versions - set(_SUPPORTED_API_VERSIONS))
    if unsupported:
        raise ValueError(
            f"unsupported plugin API version {unsupported!r}; supported {sorted(_SUPPORTED_API_VERSIONS)!r}"
        )
    if "1" in versions and (descriptor is None or len(versions) != 1 or extensions):
        raise ValueError("api_version '1' plugins follow the v1 contract (film_metadata/playback only, no extensions)")


def inspect_plugin_id(directory: Path) -> str:
    """Load a staging copy of plugin.py, run the discovery checks, and return its source id."""
    staging_id = "_staging.inspect"
    try:
        loaded = load_plugin(staging_id, directory)
        if loaded.descriptor is not None:
            return loaded.descriptor.id
        return loaded.extensions[0].id
    except ImportError as exc:
        # 安装是用户操作: 插件 import 不到模块 (第三方依赖未随主机提供, 或打包版缺该标准库模块)
        # 必须当作可读的载荷错误上报, 而不是让路由给出 500.
        raise ValueError(f"插件导入失败: {exc}") from exc
    except Exception as exc:
        # plugin.py 是不受控的第三方代码, 抛出任何异常都属于载荷错误; 与 discover 的兜底口径一致.
        raise ValueError(f"插件加载失败: {type(exc).__name__}: {exc}") from exc
    finally:
        staging = module_name(staging_id)
        sys.modules.pop(staging, None)
        for name in list(sys.modules):
            if name.startswith(f"{staging}."):
                del sys.modules[name]


def install_plugin_zip(data_dir: Path, payload: bytes) -> str:
    """Extract a zip into ``plugins/sources/<id>/`` and return the source id.

    The zip must contain ``plugin.py`` at the root or in a single top-level folder.
    An existing tree with the same id is replaced.
    """
    if len(payload) > MAX_ZIP_BYTES:
        raise ValueError("zip 过大")
    root = sources_root(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    staging = root / ".staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        _extract_zip(payload, staging)
        plugin_dir = _plugin_dir_from_extract(staging)
        plugin_id = inspect_plugin_id(plugin_dir)
        _commit_plugin_dir(root, plugin_dir, plugin_id)
        return plugin_id
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def install_plugin_path(data_dir: Path, source: Path) -> str:
    """Copy a server-side plugin directory or zip into ``plugins/sources/<id>/``."""
    resolved = source.resolve()
    if resolved.is_file():
        if resolved.suffix.casefold() != ".zip":
            raise ValueError("只接受插件目录或 zip 文件")
        return install_plugin_zip(data_dir, resolved.read_bytes())
    if not resolved.is_dir():
        raise ValueError("只接受插件目录或 zip 文件")
    if not plugin_entry(resolved).is_file():
        raise ValueError(f"目录中必须包含 {PLUGIN_ENTRY}")
    plugin_id = inspect_plugin_id(resolved)
    root = sources_root(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    _commit_plugin_dir(root, resolved, plugin_id)
    return plugin_id


def _commit_plugin_dir(root: Path, plugin_dir: Path, plugin_id: str) -> None:
    dest = root / plugin_id
    resolved_src = plugin_dir.resolve()
    resolved_dest = dest.resolve() if dest.exists() else dest
    if dest.exists() and resolved_src == resolved_dest:
        return
    if dest.exists() and resolved_dest.is_relative_to(resolved_src):
        raise ValueError("不能从包含安装目标的目录安装")
    incoming = root / f".{plugin_id}.new"
    if incoming.exists():
        shutil.rmtree(incoming)
    shutil.copytree(plugin_dir, incoming)
    old = root / f".{plugin_id}.old"
    if old.exists():
        shutil.rmtree(old)
    if dest.exists():
        dest.rename(old)
    incoming.rename(dest)
    if old.exists():
        shutil.rmtree(old)


def uninstall_plugin_tree(data_dir: Path, plugin_id: str) -> None:
    """Remove ``plugins/sources/<plugin_id>/``. Runtime data under ``plugins/<id>/`` is kept."""
    validate_external_source_id(plugin_id)
    dest = sources_root(data_dir) / plugin_id
    if not dest.is_dir():
        raise FileNotFoundError(plugin_id)
    shutil.rmtree(dest)


def _instantiate_plugin(candidate: object) -> InstalledPlugin:
    if not isinstance(candidate, type) or not issubclass(candidate, _ConfiguredPlugin):
        raise TypeError(f"{PLUGIN_ENTRY} must define a plugin subclass named {PLUGIN_CLASS_NAME} (amane.plugin base)")
    plugin = candidate()
    if not isinstance(plugin, _ConfiguredPlugin):
        raise TypeError(f"{PLUGIN_CLASS_NAME} must be a plugin base subclass from amane.plugin")
    return plugin


def _require_matching_capabilities(
    plugin: InstalledPlugin,
    descriptor: SourceDescriptor | None,
    extensions: tuple[ExtensionDescriptor, ...],
) -> None:
    """源家族能力 ↔ 类、扩展 kind ↔ 基类的双向一致校验 (API v1 思路扩展到全部契约)."""
    if descriptor is not None:
        _require_matching_source_capabilities(plugin, descriptor)
    _require_matching_extension_kinds(plugin, extensions)


def _require_matching_source_capabilities(plugin: InstalledPlugin, descriptor: SourceDescriptor) -> None:
    declared = {value for value in descriptor.capabilities if value in _SOURCE_CAPABILITY_BASES}
    unknown = sorted(set(descriptor.capabilities) - set(_SOURCE_CAPABILITY_BASES) - _V2_ONLY_CAPABILITIES)
    if unknown:
        raise ValueError(f"descriptor advertises unknown source capabilities {unknown!r}")
    if descriptor.api_version == "1":
        v2_only = _V2_ONLY_CAPABILITIES & set(descriptor.capabilities)
        if v2_only:
            raise ValueError(
                f"api_version '1' plugins cannot declare capabilities {sorted(v2_only)!r}; declare api_version '2'"
            )
    if not declared:
        raise ValueError("descriptor must advertise at least one source capability")
    for capability in declared:
        base = _SOURCE_CAPABILITY_BASES[capability]
        if not isinstance(plugin, base):
            raise ValueError(f"descriptor advertises {str(capability)!r} but Plugin does not provide it")
    for base, capabilities in _SOURCE_BASE_CAPABILITIES.items():
        if isinstance(plugin, base) and not (capabilities & declared):
            raise ValueError(
                f"plugin provides {sorted(str(item) for item in capabilities)!r} "
                "but descriptor does not advertise any of them"
            )


def _require_matching_extension_kinds(plugin: InstalledPlugin, extensions: tuple[ExtensionDescriptor, ...]) -> None:
    known = {extension.kind for extension in extensions if extension.kind in _EXTENSION_BASES}
    if extensions and not known:
        # 只声明未知 kind: 插件面向更新的宿主, 本宿主无可用贡献 (warning 已由发现期记录).
        return
    for kind, base in _EXTENSION_BASES.items():
        if kind not in known:
            continue
        if not isinstance(plugin, base):
            raise ValueError(f"extension advertises {kind!r} but Plugin does not provide it")
    for kind, base in _EXTENSION_BASES.items():
        if isinstance(plugin, base) and kind not in known:
            raise ValueError(f"plugin provides the {kind!r} extension but does not declare its kind")


def _plugin_dir_from_extract(root: Path) -> Path:
    if plugin_entry(root).is_file():
        return root
    children = [path for path in root.iterdir() if path.is_dir() and path.name.casefold() not in _SKIP_EXTRACT_DIRS]
    files = [path for path in root.iterdir() if path.is_file() and path.name != ".DS_Store"]
    if len(children) == 1 and not files and plugin_entry(children[0]).is_file():
        return children[0]
    raise ValueError(f"zip 必须在根目录或单一顶层文件夹中包含 {PLUGIN_ENTRY}")


def _extract_zip(payload: bytes, dest: Path) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        # BadZipFile 不是 ValueError, 不转换的话路由会给出 500.
        raise ValueError("不是有效的 zip 文件") from exc
    with archive:
        total = 0
        for info in archive.infolist():
            name = Path(info.filename.replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts:
                raise ValueError("zip 含有非法路径")
            if info.is_dir():
                continue
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("zip 解压后过大")
        archive.extractall(dest)
