"""由已注册爬虫的 ``profile()`` 推导站点角色与内置来源声明, 供配置 schema、运行时校验与工厂共用.

不写入 HotSettings. 双料站 = 同一 ``SiteName`` 同时出现在影片 / 演员注册表, 不允许手写名单.
演员站的插件部分由 descriptor 能力声明, 分类走「静态内置 ∪ 插件 descriptor」合并判定.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any, cast, overload

from pydantic.config import JsonDict

from ..enums import SiteName
from ..plugins.models import SourceCapability, SourceDescriptor, SourceTrait, is_external_source_id
from . import actor_registry, registry

_ACTOR_PROFILE = SourceCapability.ACTOR_PROFILE
_ACTOR_IMAGE = SourceCapability.ACTOR_IMAGE


def _actor_sites(capability: SourceCapability) -> tuple[SiteName, ...]:
    sites: list[SiteName] = []
    for cls in actor_registry.classes():
        profile = cls.profile()
        if capability not in profile.capabilities:
            continue
        name = profile.name
        sites.append(name if isinstance(name, SiteName) else SiteName(str(name)))
    return tuple(sites)


# 列表顺序 = actor_registry.register 顺序, 即默认 profile_sites / image_sites 优先级.
ACTOR_PROFILE_SITES: tuple[SiteName, ...] = _actor_sites(_ACTOR_PROFILE)
ACTOR_IMAGE_SITES: tuple[SiteName, ...] = _actor_sites(_ACTOR_IMAGE)

_ACTOR_SITE_SET = frozenset({*ACTOR_PROFILE_SITES, *ACTOR_IMAGE_SITES})
_FILM_SITE_SET = frozenset(SiteName(s) for s in registry.sites())

# 仅注册演员、未出现在影片 registry 的站. 双料站同时在两边, 不在此集合.
ACTOR_ONLY_SITES: frozenset[SiteName] = _ACTOR_SITE_SET - _FILM_SITE_SET

# 成员序跟 SiteName 字母序, 保证 schema enum 稳定.
FILM_METADATA_SITES: tuple[SiteName, ...] = tuple(s for s in SiteName if s in _FILM_SITE_SET)

# 消费 FetchOptions.language 的影片站. 聚合引擎只对这些站展开 (site, lang) 节点.
MULTI_LANGUAGE_SITES: frozenset[SiteName] = frozenset(
    s
    for s in FILM_METADATA_SITES
    if (cls := registry.get(s)) is not None and SourceTrait.MULTI_LANGUAGE in cls.profile().traits
)
MULTI_LANGUAGE_SOURCE_IDS: frozenset[str] = frozenset(MULTI_LANGUAGE_SITES)


def builtin_descriptors() -> tuple[SourceDescriptor, ...]:
    """内置影片来源的声明. 插件来源由插件自己声明, 二者由 ``PluginManager`` 合成为一份目录."""
    return tuple(
        cls.profile().to_descriptor() for site in FILM_METADATA_SITES if (cls := registry.get(site)) is not None
    )


_ACTOR_PROFILE_SET = frozenset(ACTOR_PROFILE_SITES)
_ACTOR_IMAGE_SET = frozenset(ACTOR_IMAGE_SITES)


def builtin_actor_capabilities(site: str) -> frozenset[SourceCapability]:
    """内置演员站的静态能力 (import 期从 ``actor_registry`` 冻结); 非内置名 (含插件 id) → 空集.

    gfriends 等仅演员内置站不在 descriptor 目录里, 分类必须以本集合为准.
    """
    try:
        name = SiteName(site)
    except ValueError:
        return frozenset()
    caps: set[SourceCapability] = set()
    if name in _ACTOR_PROFILE_SET:
        caps.add(_ACTOR_PROFILE)
    if name in _ACTOR_IMAGE_SET:
        caps.add(_ACTOR_IMAGE)
    return frozenset(caps)


def actor_capabilities_from_descriptors(
    descriptors: Iterable[SourceDescriptor],
) -> dict[str, frozenset[SourceCapability]]:
    """插件 descriptor 声明的演员能力表 (id → ACTOR_PROFILE/ACTOR_IMAGE 集合).

    内置影片 descriptor 不携带演员能力, 不会混入; 与静态内置集合的合并判定见
    ``actor_site_capabilities``.
    """
    out: dict[str, frozenset[SourceCapability]] = {}
    for descriptor in descriptors:
        caps = frozenset(capability for capability in (_ACTOR_PROFILE, _ACTOR_IMAGE) if descriptor.supports(capability))
        if caps:
            out[descriptor.id] = caps
    return out


def actor_site_capabilities(
    site: str, plugin_capabilities: dict[str, frozenset[SourceCapability]]
) -> frozenset[SourceCapability]:
    """站点演员能力的合并判定: 静态内置集合 ∪ 插件 descriptor 能力 (handlers 分类用)."""
    return builtin_actor_capabilities(site) | plugin_capabilities.get(site, frozenset())


def validate_actor_site_list(sites: list[str], builtin: frozenset[SiteName], *, field: str) -> list[str]:
    """演员站点列表的解析期格式校验 (P4 设计 §4.7): 值须为内置演员站名或合法 namespaced 插件 id.

    解析期运行时插件目录尚未发现, 只做格式判断, 不做存在性/启用性校验 —— 那两步由
    ``PluginManager.validate_hot_settings`` 按调用路径分层承接.
    """
    bad: list[str] = []
    for site in sites:
        try:
            name = SiteName(site)
        except ValueError:
            if not is_external_source_id(site):
                bad.append(site)
            continue
        if name not in builtin:
            bad.append(site)
    if bad:
        raise ValueError(
            f"{field} contains values that are neither builtin actor sites nor namespaced plugin ids: {bad}"
        )
    return sites


def site_list_schema(sites: Sequence[SiteName], *, ordered: bool = True) -> Callable[[JsonDict], None]:
    enum_vals = list(sites)

    def extra(schema: JsonDict) -> None:
        schema["items"] = cast("JsonDict", {"type": "string", "enum": enum_vals})
        if ordered:
            schema["x-ordered"] = True

    return extra


def site_list_value_schema(sites: Sequence[SiteName], *, ordered: bool = True) -> dict[str, Any]:
    items: dict[str, Any] = {"type": "string", "enum": list(sites)}
    out: dict[str, Any] = {"items": items}
    if ordered:
        out["x-ordered"] = True
    return out


@overload
def assert_sites_allowed(
    sites: list[str],
    allowed: frozenset[SiteName] | frozenset[str],
    *,
    field: str,
    allow_external: bool = False,
) -> list[str]: ...


@overload
def assert_sites_allowed(
    sites: list[SiteName],
    allowed: frozenset[SiteName] | frozenset[str],
    *,
    field: str,
    allow_external: bool = False,
) -> list[SiteName]: ...


def assert_sites_allowed(
    sites: list[str] | list[SiteName],
    allowed: frozenset[SiteName] | frozenset[str],
    *,
    field: str,
    allow_external: bool = False,
) -> list[str] | list[SiteName]:
    """站点列表必须 ⊆ allowed; 可选放行外部 source ID. 不合法时抛 ValueError."""
    allowed_values = set(allowed)
    values = list(sites)
    bad = [
        value
        for value in values
        if value not in allowed_values and not (allow_external and is_external_source_id(value))
    ]
    if bad:
        allowed_vals = sorted(allowed_values)
        suffix = " or namespaced source ids" if allow_external else ""
        raise ValueError(f"{field} contains sites outside allowed set {allowed_vals}{suffix}: {bad}")
    return sites
