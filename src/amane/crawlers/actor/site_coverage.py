"""性别资格判定: 内置源读 ``profile().genders``, 插件源按 descriptor 评估 (P4 设计 §4.1).

两条路径语义不同: 内置的未声明站不参与, 插件 descriptor 的未声明 (None/空) 恒参与 ——
因此插件源不得复用 ``site_allows_actor_gender`` 的 registry 查询.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from ...enums import ActorGender, SiteName
from .registry import actor_registry

if TYPE_CHECKING:
    from ...plugins.models import SourceDescriptor


def site_allows_actor_gender(site: SiteName, gender: ActorGender) -> bool:
    """内置路径: unknown 仅允许同时覆盖 female 与 male 的站, 未声明站不参与."""
    cls = actor_registry.get(site)
    if cls is None:
        return False
    supported = cls.profile().genders
    if not supported:
        return False
    if gender == ActorGender.UNKNOWN:
        return ActorGender.FEMALE in supported and ActorGender.MALE in supported
    return gender in supported


def descriptor_allows_actor_gender(descriptor: SourceDescriptor, gender: ActorGender) -> bool:
    """插件路径 (设计 §4.1): None/空 = 任何性别请求都参与 (含 UNKNOWN);

    非 None 时请求性别须在集合内, UNKNOWN 仅当同时含 FEMALE 与 MALE 才参与.
    """
    supported = descriptor.genders
    if not supported:
        return True
    if gender == ActorGender.UNKNOWN:
        return ActorGender.FEMALE in supported and ActorGender.MALE in supported
    return gender in supported


def _site_allows_gender(site: str, gender: ActorGender, descriptors: Mapping[str, SourceDescriptor] | None) -> bool:
    descriptor = (descriptors or {}).get(site)
    if descriptor is not None:
        return descriptor_allows_actor_gender(descriptor, gender)
    try:
        name = SiteName(site)
    except ValueError:
        return False
    return site_allows_actor_gender(name, gender)


def filter_sites_for_gender[S: str](
    sites: Sequence[S], gender: ActorGender, *, descriptors: Mapping[str, SourceDescriptor] | None = None
) -> tuple[list[S], list[S]]:
    """保序拆分. 插件源 (descriptors 中带 actor 能力的 id) 走 descriptor 评估, 其余走内置 registry."""
    allowed: list[S] = []
    skipped: list[S] = []
    for site in sites:
        if _site_allows_gender(site, gender, descriptors):
            allowed.append(site)
        else:
            skipped.append(site)
    return allowed, skipped
