"""站点角色常量与配置 schema 收窄测试."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from amane.config.manager import ActorScrapingConfig, ScrapingConfig
from amane.crawlers import actor_registry, registry
from amane.crawlers.site_roles import (
    ACTOR_IMAGE_SITES,
    ACTOR_PROFILE_SITES,
    FILM_METADATA_SITES,
    actor_site_capabilities,
)
from amane.enums import MetadataField, SiteName
from amane.parsing import ContentType
from amane.plugin import SourceCapability


class TestSiteCapabilitySchema:
    def test_actor_profile_schema_enum(self):
        schema = ActorScrapingConfig.model_json_schema()
        items = schema["properties"]["profile_sites"]["items"]
        assert items["enum"] == list(ACTOR_PROFILE_SITES)
        assert SiteName.DMM not in items["enum"]
        assert SiteName.GFRIENDS not in items["enum"]

    def test_actor_image_schema_enum(self):
        schema = ActorScrapingConfig.model_json_schema()
        items = schema["properties"]["image_sites"]["items"]
        assert items["enum"] == list(ACTOR_IMAGE_SITES)
        assert SiteName.MINNANO not in items["enum"]

    def test_film_content_routes_value_items_enum(self):
        schema = ScrapingConfig.model_json_schema()
        props = schema["properties"]["content_routes"]["additionalProperties"]
        assert set(props["items"]["enum"]) == set(FILM_METADATA_SITES)
        assert props.get("x-ordered") is True
        assert SiteName.MINNANO not in props["items"]["enum"]
        assert SiteName.WIKIPEDIA not in props["items"]["enum"]
        assert SiteName.GFRIENDS not in props["items"]["enum"]

    def test_film_field_priority_value_items_enum(self):
        schema = ScrapingConfig.model_json_schema()
        props = schema["properties"]["field_priority"]["additionalProperties"]
        assert props["items"]["enum"] == list(FILM_METADATA_SITES)
        assert props.get("x-ordered") is True
        assert schema["properties"]["field_priority"].get("x-frozen-keys") is not True

    def test_film_field_blacklist_value_items_enum(self):
        schema = ScrapingConfig.model_json_schema()
        props = schema["properties"]["field_blacklist"]["additionalProperties"]
        assert props["items"]["enum"] == list(FILM_METADATA_SITES)
        assert props.get("x-ordered") is not True
        assert schema["properties"]["field_blacklist"].get("x-frozen-keys") is not True


class TestSiteCapabilityValidation:
    def test_actor_profile_rejects_film_only_site(self):
        with pytest.raises(ValidationError, match="profile_sites"):
            ActorScrapingConfig(profile_sites=[SiteName.DMM])

    def test_actor_profile_accepts_sites_also_in_film_registry(self):
        dual = [
            name
            for name in actor_registry.sites()
            if registry.get(name) is not None and SiteName(name) in ACTOR_PROFILE_SITES
        ]
        assert dual
        cfg = ActorScrapingConfig(profile_sites=dual)
        assert cfg.profile_sites == dual

    def test_actor_image_rejects_profile_site(self):
        with pytest.raises(ValidationError, match="image_sites"):
            ActorScrapingConfig(image_sites=[SiteName.MINNANO])

    def test_film_field_priority_rejects_actor_site(self):
        with pytest.raises(ValidationError, match="field_priority"):
            ScrapingConfig(field_priority={MetadataField.TITLE: [SiteName.MINNANO]})

    def test_film_field_blacklist_rejects_actor_site(self):
        with pytest.raises(ValidationError, match="field_blacklist"):
            ScrapingConfig(field_blacklist={MetadataField.TITLE: [SiteName.MINNANO]})

    def test_content_routes_rejects_actor_site(self):
        with pytest.raises(ValidationError, match="content_routes"):
            ScrapingConfig(content_routes={ContentType.CENSORED: [SiteName.GFRIENDS]})


class TestActorSiteParseTimeFormat:
    """解析期只做格式校验 (设计 §4.7): 合法 namespaced 插件 id 不做存在性/启用性判断."""

    @pytest.mark.parametrize("site", ["acme.actor", "a.b.c", "z9.name-x"])
    def test_profile_sites_accept_namespaced_plugin_ids(self, site: str):
        cfg = ActorScrapingConfig(profile_sites=["minnano", site])
        assert cfg.profile_sites == ["minnano", site]

    def test_image_sites_accept_namespaced_plugin_ids(self):
        cfg = ActorScrapingConfig(image_sites=["gfriends", "acme.img"])
        assert cfg.image_sites == ["gfriends", "acme.img"]

    @pytest.mark.parametrize(
        "site", ["", "NoDot", "acme.", ".lead", "plugin.x", "javdb.mirror", "amane.x", "builtin.x"]
    )
    def test_profile_sites_reject_invalid_format(self, site: str):
        with pytest.raises(ValidationError, match="profile_sites"):
            ActorScrapingConfig(profile_sites=[site])

    def test_profile_sites_reject_film_only_builtin_site(self):
        with pytest.raises(ValidationError, match="profile_sites"):
            ActorScrapingConfig(profile_sites=[SiteName.DMM])

    def test_image_sites_reject_profile_builtin_site(self):
        with pytest.raises(ValidationError, match="image_sites"):
            ActorScrapingConfig(image_sites=["minnano"])


class TestActorSiteCapabilityMerge:
    """分类走「静态内置 ∪ 插件 descriptor」合并判定; gfriends 等仅演员内置站的分类不变."""

    def test_gfriends_classification_unregressed(self):
        assert actor_site_capabilities("gfriends", {}) == frozenset({SourceCapability.ACTOR_IMAGE})
        assert actor_site_capabilities("minnano", {}) == frozenset({SourceCapability.ACTOR_PROFILE})
        assert actor_site_capabilities("dmm", {}) == frozenset()

    def test_plugin_capabilities_merged_by_id(self):
        caps = actor_site_capabilities("acme.actor", {"acme.actor": frozenset({SourceCapability.ACTOR_PROFILE})})
        assert caps == frozenset({SourceCapability.ACTOR_PROFILE})
        both = actor_site_capabilities(
            "acme.both",
            {"acme.both": frozenset({SourceCapability.ACTOR_PROFILE, SourceCapability.ACTOR_IMAGE})},
        )
        assert both == frozenset({SourceCapability.ACTOR_PROFILE, SourceCapability.ACTOR_IMAGE})

    def test_unknown_site_yields_no_capability(self):
        assert actor_site_capabilities("acme.gone", {}) == frozenset()
