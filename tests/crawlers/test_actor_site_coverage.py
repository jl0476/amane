"""演员站点性别覆盖 — 女-only / 双向 / 非演员站 / 保序过滤, 插件 descriptor 评估路径."""

from __future__ import annotations

import pytest

from amane.crawlers.actor import (
    descriptor_allows_actor_gender,
    filter_sites_for_gender,
    site_allows_actor_gender,
)
from amane.enums import ActorGender, SiteName
from amane.plugin import SourceCapability, SourceDescriptor

FEMALE, MALE, UNKNOWN = ActorGender.FEMALE, ActorGender.MALE, ActorGender.UNKNOWN


@pytest.mark.parametrize(
    ("site", "gender", "allowed"),
    [
        (SiteName.MINNANO, ActorGender.FEMALE, True),
        (SiteName.MINNANO, ActorGender.MALE, False),
        (SiteName.MINNANO, ActorGender.UNKNOWN, False),
        (SiteName.GFRIENDS, ActorGender.FEMALE, True),
        (SiteName.GFRIENDS, ActorGender.MALE, False),
        (SiteName.JAVDB, ActorGender.FEMALE, True),
        (SiteName.JAVDB, ActorGender.MALE, True),
        (SiteName.JAVDB, ActorGender.UNKNOWN, True),
        (SiteName.WIKIPEDIA, ActorGender.UNKNOWN, True),
        (SiteName.DMM, ActorGender.FEMALE, False),
        (SiteName.DMM, ActorGender.UNKNOWN, False),
    ],
)
def test_site_allows_actor_gender(site: SiteName, gender: ActorGender, allowed: bool) -> None:
    assert site_allows_actor_gender(site, gender) is allowed


def test_filter_sites_preserves_order_and_splits() -> None:
    configured = [SiteName.MINNANO, SiteName.JAVDB, SiteName.GFRIENDS, SiteName.DMM]
    allowed, skipped = filter_sites_for_gender(configured, ActorGender.MALE)
    assert allowed == [SiteName.JAVDB]
    assert skipped == [SiteName.MINNANO, SiteName.GFRIENDS, SiteName.DMM]


def _actor_descriptor(genders: frozenset[ActorGender] | None) -> SourceDescriptor:
    return SourceDescriptor(
        id="acme.actor",
        name="Actor plugin",
        capabilities=frozenset({SourceCapability.ACTOR_PROFILE}),
        genders=genders,
    )


@pytest.mark.parametrize(
    ("genders", "gender", "allowed"),
    [
        (None, FEMALE, True),
        (None, MALE, True),
        (None, UNKNOWN, True),
        (frozenset(), UNKNOWN, True),
        (frozenset({FEMALE}), FEMALE, True),
        (frozenset({FEMALE}), MALE, False),
        (frozenset({FEMALE}), UNKNOWN, False),
        (frozenset({FEMALE, MALE}), UNKNOWN, True),
        (frozenset({FEMALE, MALE}), MALE, True),
    ],
)
def test_descriptor_allows_actor_gender(
    genders: frozenset[ActorGender] | None, gender: ActorGender, allowed: bool
) -> None:
    """v2 descriptor 语义: None/空恒参与 (含 UNKNOWN); 声明后 UNKNOWN 需同时含双性别."""
    assert descriptor_allows_actor_gender(_actor_descriptor(genders), gender) is allowed


def test_filter_sites_for_gender_merges_plugin_descriptors() -> None:
    """插件源按 descriptor 评估, 内置站仍走 registry 查询, 保序拆分."""
    descriptor = _actor_descriptor(None)
    allowed, skipped = filter_sites_for_gender(
        ["acme.actor", SiteName.MINNANO, SiteName.JAVDB],
        ActorGender.UNKNOWN,
        descriptors={"acme.actor": descriptor},
    )
    assert allowed == ["acme.actor", SiteName.JAVDB]
    assert skipped == [SiteName.MINNANO]

    declared = _actor_descriptor(frozenset({FEMALE}))
    allowed, skipped = filter_sites_for_gender(
        ["acme.actor", SiteName.MINNANO], MALE, descriptors={"acme.actor": declared}
    )
    assert allowed == []
    assert skipped == ["acme.actor", SiteName.MINNANO]


def test_filter_sites_for_gender_plugin_without_descriptor_falls_back_to_builtin() -> None:
    """插件 id 无 descriptor 时按内置路径评估: 非内置名不参与."""
    allowed, skipped = filter_sites_for_gender(["acme.gone"], UNKNOWN)
    assert allowed == []
    assert skipped == ["acme.gone"]
