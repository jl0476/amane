"""ConfigManager 测试 - ColdSettings, HotSettings, ConfigManager"""

import json
import os
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import BaseModel, ValidationError

from amane.app.bootstrap import build_safe_dirs
from amane.config import (
    SAFE_DIRS_ALLOW_ALL,
    AdditionalTagsConfig,
    BrowserConfig,
    CategoryRule,
    ColdSettings,
    ConfigManager,
    DownloadableResource,
    HotSettings,
    MediaServerConfig,
    MetadataConfig,
    NamingConfig,
    NfoConfig,
    OrganizeCommonConfig,
    ScrapingConfig,
    SiteConfig,
    WatermarkConfig,
    WorkerConfig,
)
from amane.config.manager import _CURL_PROXY_SCHEMES, LANG_METADATA_FIELD_SET, WatermarkTarget
from amane.enums import (
    ApiType,
    BrowserBackendName,
    BrowserMode,
    Language,
    LinkMode,
    MetadataField,
    SiteName,
    WatermarkCorner,
    WatermarkKind,
)
from amane.library.rules import DEFAULT_SUBTITLE_EXTENSIONS
from amane.organize.path_templates import VIDEO_TEMPLATE_DEFAULT
from amane.parsing import ContentType

# ---------------------------------------------------------------------------
# ColdSettings
# ---------------------------------------------------------------------------

_CONTROL_CHAR_PROXIES = [
    ("\n", "\\n"),
    ("\t", "\\t"),
    ("\r", "\\r"),
    ("\x00", "\\u0000"),
    ("\x0b", "\\u000b"),
    ("\x0c", "\\u000c"),
    ("\x1b", "\\u001b"),
    ("\x7f", "\\u007f"),
]
"""主机名里的控制字符及其 TOML 转义写法.

TOML 的基本字符串里控制字符必须转义, 否则 TOML 自身就解析失败 —— 用例写的是转义后的形态.
"""

_CURL_REJECTED_PROXIES = [
    "http://user:p@ss@proxy.corp.example.com:8080",
    "http://user:pa ss@1.2.3.4:8080",
    "http://proxy host:3128",
    "http://127.0.0.1 :1080",
    "http://ho|st:8080",
]
"""libcurl 判为**语法错**的代理地址 (httpx2 一律接受)."""


class TestColdSettings:
    """ColdSettings: 仅环境变量, 不可变"""

    def test_supervised_env(self):
        with patch.dict(os.environ, {"AMANE_SUPERVISED": "1"}):
            assert ColdSettings().supervised is True

    def test_update_url_env(self):
        with patch.dict(os.environ, {"AMANE_UPDATE_URL": "http://127.0.0.1:18765/releases/latest"}):
            assert ColdSettings().update_url == "http://127.0.0.1:18765/releases/latest"

    def test_update_url_empty_env(self):
        with patch.dict(os.environ, {"AMANE_UPDATE_URL": ""}):
            assert ColdSettings().update_url is None

    def test_env_override(self, tmp_path: Path):
        """AMANE_DATA_DIR 环境变量覆盖默认值"""
        custom_dir = tmp_path / "custom_data"
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(custom_dir)}, clear=False):
            s = ColdSettings()
            assert s.data_dir == custom_dir

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("ALLOW_ALL", "ALLOW_ALL"),
            ("  ALLOW_ALL  ", "ALLOW_ALL"),
            ("", None),
            ("   ", None),
            ("allow_all", [Path("allow_all")]),
            ("ALLOW_ALL,/media", [Path("ALLOW_ALL"), Path("/media")]),
            ("/media,/data", [Path("/media"), Path("/data")]),
        ],
    )
    def test_parse_safe_dirs(self, raw: str, expected: object):
        """整段 ALLOW_ALL 才是哨兵; 大小写不同或夹在列表里都当普通路径."""
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": raw}):
            assert ColdSettings().safe_dirs == expected

    def test_parse_safe_dirs_rejects_non_path_value(self):
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": ""}), pytest.raises(ValidationError):
            ColdSettings(safe_dirs=123)  # type: ignore[arg-type]


class TestBuildSafeDirs:
    """build_safe_dirs: ALLOW_ALL / 显式路径 / library 回退."""

    def test_allow_all_is_unrestricted(self, tmp_path: Path):
        watch = tmp_path / "lib"
        watch.mkdir()
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": SAFE_DIRS_ALLOW_ALL}):
            assert build_safe_dirs(ColdSettings(), [str(watch)]) is None

    def test_explicit_existing_dirs(self, tmp_path: Path):
        a = tmp_path / "a"
        b = tmp_path / "b"
        a.mkdir()
        b.mkdir()
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": f"{a},{b}"}):
            got = build_safe_dirs(ColdSettings(), [])
        assert got is not None
        assert set(got) == {a.resolve(), b.resolve()}

    def test_explicit_missing_dirs_dropped(self, tmp_path: Path):
        existing = tmp_path / "ok"
        existing.mkdir()
        missing = tmp_path / "gone"
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": f"{existing},{missing}"}):
            got = build_safe_dirs(ColdSettings(), [])
        assert got == [existing.resolve()]

    def test_explicit_all_missing_is_empty_not_unrestricted(self, tmp_path: Path):
        missing = tmp_path / "gone"
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": str(missing)}):
            assert build_safe_dirs(ColdSettings(), []) == []

    def test_unset_falls_back_to_library_paths(self, tmp_path: Path):
        lib = tmp_path / "lib"
        lib.mkdir()
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": ""}):
            got = build_safe_dirs(ColdSettings(), [str(lib), str(tmp_path / "missing")])
        assert got == [lib.resolve()]

    def test_unset_no_libraries_is_empty(self):
        with patch.dict(os.environ, {"AMANE_SAFE_DIRS": ""}):
            assert build_safe_dirs(ColdSettings(), []) == []


# ---------------------------------------------------------------------------
# HotSettings
# ---------------------------------------------------------------------------


class TestHotSettings:
    """HotSettings: 嵌套结构, 带验证, extra=forbid"""

    def test_unknown_field_rejected(self):
        """未知字段应抛出 ValidationError"""
        with pytest.raises(ValidationError, match=r"Extra inputs are not permitted"):
            HotSettings(unknown_field="value")  # type: ignore[call-arg]

    def test_concurrency_too_low(self):
        """worker.concurrency < 1 被拒绝"""
        with pytest.raises(ValidationError, match=r"greater than or equal to 1"):
            HotSettings(worker=WorkerConfig(concurrency=0))

    def test_poll_interval_too_low(self):
        """worker.poll_interval < 0.1 被拒绝"""
        with pytest.raises(ValidationError, match=r"greater than or equal to 0.1"):
            HotSettings(worker=WorkerConfig(poll_interval=0.01))

    def test_poll_interval_too_high(self):
        """worker.poll_interval > 10.0 被拒绝"""
        with pytest.raises(ValidationError, match=r"less than or equal to 10"):
            HotSettings(worker=WorkerConfig(poll_interval=11.0))


COMMON_DEFAULTS: list[tuple[str, object]] = [
    ("overwrite_video", False),
    ("overwrite_image", True),
]

NAMING_DEFAULTS: list[tuple[str, object]] = [
    ("syntax", "native"),
    ("video_template", VIDEO_TEMPLATE_DEFAULT),
    ("link_template", None),
    ("link_mode", LinkMode.STRM),
    ("strm_content_template", None),
    ("thumb_template", None),
    ("poster_template", None),
    ("fanart_template", None),
    ("extrafanart_template", None),
    ("extrafanart_name_template", None),
    ("nfo_template", None),
    ("trailer_template", None),
    ("subtitle_template", None),
    ("subtitle_extensions", list(DEFAULT_SUBTITLE_EXTENSIONS)),
    ("write_nfo", True),
    ("copy_resources", list(DownloadableResource)),
    ("category_mapping", {}),
    ("category_rules", []),
]

NFO_DEFAULTS: list[tuple[str, object]] = [
    ("title", True),
    ("originaltitle", True),
    ("originaltitle_source", "title"),
    ("sorttitle", True),
    ("plot", True),
    ("outline", True),
    ("outline_summary", False),
    ("originalplot", False),
    ("actor", True),
    ("director", True),
    ("premiered", True),
    ("releasedate", True),
    ("year", True),
    ("num", True),
    ("runtime", True),
    ("votes", False),
    ("score", True),
    ("country", False),
    ("mpaa", True),
    ("mpaa_value", "JP-18+"),
    ("customrating", False),
    ("series", True),
    ("set", True),
    ("tag", True),
    ("genre", True),
    ("studio", True),
    ("maker", True),
    ("publisher", True),
    ("label", True),
    ("poster", True),
    ("cover", True),
    ("fanart", True),
    ("trailer", True),
    ("website", False),
    ("external_ids", True),
    ("add_part_to_title", False),
    ("add_translated_by", False),
    ("tagline_format", None),
    ("title_format", None),
    ("set_by_actress", False),
    ("set_by_serial_name", False),
    ("set_by_series", False),
    ("additional_tags", AdditionalTagsConfig().model_dump()),
]


class TestOrganizeSections:
    """HotSettings 的 common / naming / nfo 三个 section: 默认值与 extra=forbid."""

    def test_hot_settings_has_new_sections(self) -> None:
        """三个 section 已挂载, 默认实例与单独构造等价."""
        hot = HotSettings()
        assert hot.common == OrganizeCommonConfig()
        assert hot.naming == NamingConfig()
        assert hot.nfo == NfoConfig()

    @pytest.mark.parametrize(("field", "expected"), COMMON_DEFAULTS)
    def test_common_defaults(self, field: str, expected: object) -> None:
        assert OrganizeCommonConfig().model_dump()[field] == expected

    @pytest.mark.parametrize(("field", "expected"), NAMING_DEFAULTS)
    def test_naming_defaults(self, field: str, expected: object) -> None:
        assert NamingConfig().model_dump()[field] == expected

    def test_naming_field_set(self) -> None:
        """naming 恰好包含 15 个模板类字段与 syntax, 不允许增减."""
        assert set(NamingConfig.model_fields) == {name for name, _ in NAMING_DEFAULTS}

    @pytest.mark.parametrize(("field", "expected"), NFO_DEFAULTS)
    def test_nfo_defaults(self, field: str, expected: object) -> None:
        assert NfoConfig().model_dump()[field] == expected

    def test_nfo_field_set(self) -> None:
        """nfo 的字段集合与规格 3.4.3 的清单一致."""
        assert set(NfoConfig.model_fields) == {name for name, _ in NFO_DEFAULTS}

    @pytest.mark.parametrize(
        ("model", "payload"),
        [
            (OrganizeCommonConfig, {"not_a_field": True}),
            (NamingConfig, {"not_a_field": "x"}),
            (NfoConfig, {"not_a_field": True}),
        ],
    )
    def test_unknown_section_key_rejected(self, model: type[BaseModel], payload: dict[str, object]) -> None:
        """section 模型各自 extra=forbid, 未知键抛 ValidationError."""
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            model(**payload)

    @pytest.mark.parametrize(
        "payload",
        [
            {"category_mapping": {"movie": "x"}},
            {"category_mapping": {"Censored": "x"}},
            {"category_mapping": {"censored": ""}},
            {"category_mapping": {"censored": "  "}},
            {"category_rules": [{"pattern": "(", "category": "x"}]},
            {"category_rules": [{"pattern": "*", "category": "x"}]},
            {"category_rules": [{"pattern": "ABC", "category": ""}]},
            {"category_rules": [{"pattern": "ABC", "category": " "}]},
        ],
    )
    def test_category_config_rejected(self, payload: dict[str, Any]) -> None:
        """category_mapping 键限定 ContentType 值且值非空, category_rules.pattern 须可编译且 category 非空."""
        with pytest.raises(ValidationError):
            NamingConfig(**payload)

    def test_category_config_accepted(self) -> None:
        """合法键值与规则原样保存; 键域为 ContentType 七成员的小写枚举值."""
        naming = NamingConfig(
            category_mapping={"censored": "有码", "western": "Movies/Western"},
            category_rules=[CategoryRule(pattern="^ABC", category="Mine")],
        )
        assert naming.category_mapping == {"censored": "有码", "western": "Movies/Western"}
        assert naming.category_rules[0].pattern == "^ABC"
        assert naming.category_rules[0].category == "Mine"

    @pytest.mark.parametrize(
        "patch",
        [
            {"common": {"not_a_field": True}},
            {"naming": {"not_a_field": "x"}},
            {"nfo": {"not_a_field": True}},
        ],
    )
    def test_hot_settings_rejects_unknown_key_in_new_sections(self, patch: dict[str, object]) -> None:
        """挂载后向新 section 塞未知键同样被拒绝."""
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            HotSettings.model_validate(patch)


class TestMediaServerConfig:
    """Emby / Jellyfin 推送配置的归一化与启用判据."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (" http://media.local:8096/ ", "http://media.local:8096"),
            ("https://media.example/api/", "https://media.example/api"),
            (None, None),
            ("", None),
            ("   ", None),
        ],
    )
    def test_url_normalized(self, raw: str | None, expected: str | None):
        assert MediaServerConfig(url=raw).url == expected

    def test_url_requires_scheme(self):
        with pytest.raises(ValidationError, match=r"http://"):
            MediaServerConfig(url="media.local:8096")

    @pytest.mark.parametrize(
        ("url", "api_key", "expected"),
        [
            ("http://media.local", "key", True),
            ("http://media.local", None, False),
            ("http://media.local", "   ", False),
            (None, "key", False),
            ("", "", False),
        ],
    )
    def test_enabled(self, url: str, api_key: str | None, expected: bool):
        assert MediaServerConfig(url=url, api_key=api_key).enabled is expected


class TestScrapingDownloadResources:
    """download_resources 旧字段迁移."""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            (
                {"download_thumb": True, "download_extrafanart": True},
                [
                    DownloadableResource.thumb,
                    DownloadableResource.poster,
                    DownloadableResource.trailer,
                    DownloadableResource.extrafanart,
                ],
            ),
            (
                {"download_thumb": False, "download_extrafanart": True},
                [DownloadableResource.extrafanart],
            ),
            (
                {"download_thumb": True, "download_extrafanart": False},
                [
                    DownloadableResource.thumb,
                    DownloadableResource.poster,
                    DownloadableResource.trailer,
                ],
            ),
            (
                {"download_thumb": False, "download_extrafanart": False},
                [],
            ),
        ],
    )
    def test_legacy_bool_migration(self, payload: dict, expected: list[DownloadableResource]):
        cfg = ScrapingConfig.model_validate(payload)
        assert cfg.download_resources == expected

    def test_removed_fields_ignored(self):
        cfg = ScrapingConfig.model_validate({"skip_existing": False, "write_nfo": False})
        assert "skip_existing" not in type(cfg).model_fields
        assert "write_nfo" not in type(cfg).model_fields


class TestDebugCaptureMigration:
    def test_scraping_debug_capture_moves_to_logging(self):
        cfg = HotSettings.model_validate({"scraping": {"debug_capture": True}})
        assert cfg.logging.debug_capture is True

    def test_logging_debug_capture_wins_if_both_present(self):
        cfg = HotSettings.model_validate({"scraping": {"debug_capture": True}, "logging": {"debug_capture": False}})
        assert cfg.logging.debug_capture is False


class TestBrowserTimeoutMigration:
    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ({"network": {"browser_timeout": 45000}}, 45000),
            ({"network": {"browser": {"backend": "camoufox", "timeout": 60000}}}, 60000),
            ({"network": {"browser_timeout": 45000, "browser": {"timeout": 60000}}}, 60000),
            ({"network": {"browser": {"backend": "solver"}}}, 30000),
        ],
    )
    def test_browser_timeout_moves_into_browser_config(self, payload: dict, expected: int):
        cfg = HotSettings.model_validate(payload)
        assert cfg.network.browser.timeout == expected

    def test_migrated_value_still_validated(self):
        with pytest.raises(ValidationError):
            HotSettings.model_validate({"network": {"browser_timeout": 1000}})


class TestBrowserConfigValidation:
    @pytest.mark.parametrize("url", ["127.0.0.1:8191", "ftp://solver.local"])
    def test_solver_url_requires_http_scheme(self, url: str):
        with pytest.raises(ValidationError):
            BrowserConfig(solver_url=url)

    def test_solver_url_accepts_https(self):
        assert BrowserConfig(solver_url="https://solver.local:8191").solver_url == "https://solver.local:8191"

    @pytest.mark.parametrize("url", ["127.0.0.1:9222", "ftp://remote.local", "ws://remote.local:9222"])
    def test_cdp_endpoint_requires_http_scheme(self, url: str):
        with pytest.raises(ValidationError):
            BrowserConfig(cdp_endpoint=url)

    def test_cdp_endpoint_accepts_remote_http(self):
        assert BrowserConfig(cdp_endpoint="http://10.0.0.5:9222").cdp_endpoint == "http://10.0.0.5:9222"

    def test_cdp_endpoint_default_is_local(self):
        assert BrowserConfig().cdp_endpoint == "http://127.0.0.1:9222"


class TestBrowserBackendAvailability:
    def test_default_is_off(self):
        assert BrowserConfig().backend is BrowserBackendName.OFF

    @pytest.mark.parametrize("backend", [BrowserBackendName.OFF, BrowserBackendName.SOLVER])
    def test_off_and_solver_skip_engine_import(self, monkeypatch: pytest.MonkeyPatch, backend: BrowserBackendName):
        def _raise(name: str) -> None:
            raise ImportError(name)

        monkeypatch.setattr("amane.config.manager.importlib.import_module", _raise)

        assert BrowserConfig(backend=backend).backend is backend

    def test_unavailable_engine_rejected(self, monkeypatch: pytest.MonkeyPatch):
        def _raise(name: str) -> None:
            raise ImportError(name)

        monkeypatch.setattr("amane.config.manager.importlib.import_module", _raise)

        with pytest.raises(ValidationError, match="请改用 solver"):
            BrowserConfig(backend=BrowserBackendName.CAMOUFOX)
        with pytest.raises(ValidationError, match="请改用 solver"):
            SiteConfig(browser_backend=BrowserBackendName.PATCHRIGHT)

    def test_cdp_backend_requires_patchright(self, monkeypatch: pytest.MonkeyPatch):
        """CDP 后端只用 patchright 当遥控器, 但仍要求模块在分发里."""

        def _raise(name: str) -> None:
            raise ImportError(name)

        monkeypatch.setattr("amane.config.manager.importlib.import_module", _raise)

        with pytest.raises(ValidationError, match="请改用 solver"):
            BrowserConfig(backend=BrowserBackendName.CDP)

    def test_cdp_backend_accepted_when_patchright_present(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("amane.config.manager.importlib.import_module", lambda name: object())

        assert BrowserConfig(backend=BrowserBackendName.CDP).backend is BrowserBackendName.CDP


class TestSiteBrowserMode:
    def test_default_is_auto(self):
        assert SiteConfig().use_browser is BrowserMode.AUTO

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (True, BrowserMode.ALWAYS),
            (False, BrowserMode.OFF),
            ("auto", BrowserMode.AUTO),
            ("always", BrowserMode.ALWAYS),
            ("off", BrowserMode.OFF),
        ],
    )
    def test_accepts_modes_and_legacy_bool(self, raw: object, expected: BrowserMode):
        assert SiteConfig.model_validate({"use_browser": raw}).use_browser is expected

    def test_rejects_unknown_mode(self):
        with pytest.raises(ValidationError):
            SiteConfig.model_validate({"use_browser": "browser"})


class TestSiteProxy:
    """代理地址必须带协议 (curl 需要它区分 http 与 socks), 空白归一为未配置.

    `SiteConfig.proxy` 与 `NetworkConfig.proxy` 共用同一套校验: 后者若放行畸形值,
    `redact_hot` 的 proxy 分支会在 `Recorder.begin` 抛错, **所有**任务失去记录.
    """

    @pytest.mark.parametrize(
        "value",
        [
            "http://127.0.0.1:7890",
            "https://proxy.example:8443",
            "socks5://127.0.0.1:1080",
            "socks5h://user:pass@proxy.example:1080",
        ],
    )
    def test_accepts_supported_schemes(self, value: str):
        assert SiteConfig(proxy=value).proxy == value

    @pytest.mark.parametrize("value", ["socks4://127.0.0.1:1080", "socks4a://127.0.0.1:1080"])
    def test_site_proxy_accepts_schemes_only_curl_supports(self, value: str):
        """站点代理只作用于抓取 (curl_cffi), 故可接受 socks4/socks4a.

        与全局代理不同: 后者还要用于播放 (httpx), 只被一个栈接受的协议会让服务起不来.
        """
        assert SiteConfig(proxy=value).proxy == value

    @pytest.mark.parametrize("value", ["socks4://127.0.0.1:1080", "socks4a://127.0.0.1:1080"])
    def test_global_proxy_drops_schemes_only_curl_supports(self, value: str):
        """全局代理还要用于播放 (httpx 不支持 socks4/socks4a), 故降级为未配置.

        只被一个栈接受的协议会让播放客户端在**启动时**抛 "Unknown scheme for proxy URL",
        服务直接起不来 —— 声明一个用不了的协议没有意义.
        """
        settings = HotSettings.model_validate({"network": {"proxy": value}})
        assert settings.network.proxy is None

    def test_rejection_hint_lists_accepted_schemes(self):
        """报错文案列出的协议必须与**该校验器实际接受的集合**一致.

        站点代理接受 6 个协议 (含 socks4/socks4a), 文案却只列 4 个时, 用户按提示填
        `socks4://` 会被拒 —— 提示把用户引向一条无效路径.
        """
        with pytest.raises(ValidationError) as excinfo:
            SiteConfig.model_validate({"proxy": "ftp://127.0.0.1:1080"})

        message = str(excinfo.value)
        for scheme in _CURL_PROXY_SCHEMES:
            assert scheme in message
        # 只属于全局代理的协议口径不属于站点代理 —— 但 socks4/socks4a 必须在列.
        assert "socks4" in message
        assert "socks4a" in message

    @pytest.mark.parametrize("value", ["", "   "])
    def test_blank_becomes_unset(self, value: str):
        assert SiteConfig(proxy=value).proxy is None
        assert HotSettings.model_validate({"network": {"proxy": value}}).network.proxy is None

    @pytest.mark.parametrize(
        "value",
        [
            "127.0.0.1:1080",  # 无协议: 无法区分 http 与 socks
            "ftp://127.0.0.1:1080",
            "socks5://",
            "socks5://:1080",
            "not a url",
        ],
    )
    def test_rejects_invalid(self, value: str):
        with pytest.raises(ValidationError, match="代理地址必须带协议"):
            SiteConfig(proxy=value)

    @pytest.mark.parametrize(
        "value",
        [
            "http://u:p@host：8080",
            "http://u:p@host:99999",
            "127.0.0.1:1080",
        ],
    )
    def test_network_config_drops_malformed(self, value: str):
        """全局代理的畸形值降为未配置 —— 不抛错, 也不留一个起不来的配置.

        严格校验只用于站点代理; 全局代理降级处理, 见 TestMalformedProxySurvivability.
        """
        settings = HotSettings.model_validate({"network": {"proxy": value}})
        assert settings.network.proxy is None

    def test_defaults(self):
        cfg = SiteConfig()
        assert cfg.proxy is None
        assert cfg.use_proxy is True


class TestScrapingPriorityMigration:
    def test_default_priority_reorders_routes(self):
        cfg = ScrapingConfig.model_validate(
            {
                "default_priority": ["javbus", "javdb"],
                "content_routes": {"censored": ["javdb", "dmm", "javbus"]},
            }
        )
        assert cfg.content_routes[ContentType.CENSORED] == [SiteName.JAVBUS, SiteName.JAVDB, SiteName.DMM]

    def test_strips_empty_field_priority(self):
        cfg = ScrapingConfig.model_validate({"field_priority": {"title": [], "plot": ["dmm"]}})
        assert MetadataField.TITLE not in cfg.field_priority
        assert cfg.field_priority[MetadataField.PLOT] == [SiteName.DMM]

    def test_strips_empty_field_blacklist(self):
        cfg = ScrapingConfig.model_validate({"field_blacklist": {"title": [], "plot": ["dmm"]}})
        assert MetadataField.TITLE not in cfg.field_blacklist
        assert cfg.field_blacklist[MetadataField.PLOT] == [SiteName.DMM]

    def test_no_default_priority_keeps_route_order(self):
        cfg = ScrapingConfig.model_validate({"content_routes": {"censored": ["javbus", "javdb"]}})
        assert cfg.content_routes[ContentType.CENSORED] == [SiteName.JAVBUS, SiteName.JAVDB]
        assert set(cfg.content_routes) == set(ContentType)
        assert cfg.content_routes[ContentType.FC2] == ScrapingConfig().content_routes[ContentType.FC2]

    def test_default_routes_type_specific_heads(self):
        routes = ScrapingConfig().content_routes
        assert routes[ContentType.AMATEUR][0] == SiteName.MGSTAGE
        assert routes[ContentType.CHINESE][0] == SiteName.IQQTV
        assert routes[ContentType.HENTAI][0] == SiteName.GETCHU
        assert routes[ContentType.WESTERN][0] == SiteName.THEPORNDB
        assert SiteName.AVSOX in routes[ContentType.UNCENSORED]
        assert SiteName.FC2PPVDB in routes[ContentType.FC2]
        # 官方电子市场下架的作品只剩索引站在线看站收录, airav 排在 fc2 路线的链尾
        assert routes[ContentType.FC2][-1] == SiteName.AIRAV
        assert SiteName.OFFICIAL in routes[ContentType.CENSORED]


class TestFrozenKeyDictCompleteness:
    """x-frozen-keys 全量 dict 缺 key 必须按代码枚举补齐, 未知 key 丢弃."""

    def test_defaults_cover_canonical_keys(self):
        cfg = ScrapingConfig()
        assert set(cfg.site_config) == set(SiteName)
        assert set(cfg.content_routes) == set(ContentType)
        assert MetadataField.TITLE in cfg.field_language
        assert set(cfg.field_language) == LANG_METADATA_FIELD_SET

    @pytest.mark.parametrize(
        ("payload", "javdb_proxy", "javdb_rate"),
        [
            ({"javdb": {"use_proxy": False}}, False, 2),
            ({}, True, 2),
            ({"gone": {"use_proxy": False}, "javdb": {"rate_limit": 1.0}}, True, 1.0),
        ],
    )
    def test_site_config_partial_or_unknown_fills_all_sites(
        self, payload: dict, javdb_proxy: bool, javdb_rate: float
    ) -> None:
        cfg = ScrapingConfig.model_validate({"site_config": payload})
        assert set(cfg.site_config) == set(SiteName)
        assert cfg.site_config[SiteName.JAVDB].use_proxy is javdb_proxy
        assert cfg.site_config[SiteName.JAVDB].rate_limit == javdb_rate
        assert cfg.site_config[SiteName.GFRIENDS].use_proxy is True

    @pytest.mark.parametrize(
        ("payload", "censored"),
        [
            ({"censored": ["javbus"]}, [SiteName.JAVBUS]),
            ({}, None),
            ({"gone": ["javdb"], "censored": ["javbus", "dmm"]}, [SiteName.JAVBUS, SiteName.DMM]),
        ],
    )
    def test_content_routes_partial_or_unknown_fills_all_types(
        self, payload: dict, censored: list[SiteName] | None
    ) -> None:
        cfg = ScrapingConfig.model_validate({"content_routes": payload})
        defaults = ScrapingConfig()
        assert set(cfg.content_routes) == set(ContentType)
        expected = defaults.content_routes[ContentType.CENSORED] if censored is None else censored
        assert cfg.content_routes[ContentType.CENSORED] == expected
        assert cfg.content_routes[ContentType.FC2] == defaults.content_routes[ContentType.FC2]

    def test_content_routes_empty_list_kept(self):
        cfg = ScrapingConfig.model_validate({"content_routes": {"fc2": []}})
        assert cfg.content_routes[ContentType.FC2] == []
        assert cfg.content_routes[ContentType.CENSORED] == ScrapingConfig().content_routes[ContentType.CENSORED]

    @pytest.mark.parametrize(
        ("payload", "title_lang"),
        [
            ({"title": "jp"}, Language.JP),
            ({}, Language.ZH_CN),
            ({"gone": "en", "score": "en", "title": "jp"}, Language.JP),
        ],
    )
    def test_field_language_partial_or_unknown_fills_lang_fields(self, payload: dict, title_lang: Language) -> None:
        cfg = ScrapingConfig.model_validate({"field_language": payload})
        defaults = ScrapingConfig()
        assert set(cfg.field_language) == set(defaults.field_language)
        assert cfg.field_language[MetadataField.TITLE] == title_lang
        assert cfg.field_language[MetadataField.PLOT] == Language.ZH_CN
        assert MetadataField.SCORE not in cfg.field_language

    @pytest.mark.parametrize("field", ["site_config", "content_routes", "field_language"])
    def test_non_dict_rejected(self, field: str):
        with pytest.raises(ValidationError):
            ScrapingConfig.model_validate({field: "javdb"})


class TestWatermarkConfig:
    def test_partial_corners_fills_rest(self) -> None:
        cfg = WatermarkConfig.model_validate({"corners": {"definition": "top_right", "gone": "bottom_left"}})
        assert cfg.corners[WatermarkKind.DEFINITION] is WatermarkCorner.TOP_RIGHT
        assert cfg.corners[WatermarkKind.SUBTITLE] is WatermarkCorner.TOP_LEFT
        assert "gone" not in cfg.corners

    @pytest.mark.parametrize("scale", [0.02, 0.3])
    def test_scale_out_of_range(self, scale: float) -> None:
        with pytest.raises(ValidationError):
            WatermarkConfig(scale=scale)

    def test_invalid_corner_rejected(self) -> None:
        with pytest.raises(ValidationError):
            WatermarkConfig.model_validate({"corners": {"subtitle": "middle"}})

    @pytest.mark.parametrize(
        ("targets", "expected"),
        [
            pytest.param(None, ["poster", "thumb"], id="default_two_targets"),
            pytest.param(["thumb"], ["thumb"], id="single_target"),
            pytest.param(["thumb", "poster"], ["poster", "thumb"], id="two_targets_sorted"),
            pytest.param(["fanart", "thumb", "poster"], ["fanart", "poster", "thumb"], id="all_targets_sorted"),
            pytest.param([], [], id="empty_targets"),
        ],
    )
    def test_targets_json_form_is_sorted(
        self, targets: list[WatermarkTarget] | None, expected: list[WatermarkTarget]
    ) -> None:
        """JSON 形式按 sorted 输出: frozenset 迭代序随 PYTHONHASHSEED 变化, 序列化不定序会让 openapi.json 不可复现."""
        cfg = WatermarkConfig() if targets is None else WatermarkConfig(targets=frozenset(targets))

        assert cfg.model_dump(mode="json")["targets"] == expected
        assert json.loads(cfg.model_dump_json())["targets"] == expected

    def test_targets_python_form_stays_frozenset(self) -> None:
        """Python 形式仍是集合: field_serializer 只作用于 JSON 形式, 不得改变 Python 侧的集合语义."""
        cfg = WatermarkConfig(targets=frozenset({"fanart", "thumb"}))

        dumped = cfg.model_dump()

        assert isinstance(dumped["targets"], frozenset)
        assert dumped["targets"] == frozenset({"fanart", "thumb"})


# ---------------------------------------------------------------------------
# ConfigManager.update()
# ---------------------------------------------------------------------------


class TestConfigManagerUpdate:
    """ConfigManager.update() - patch 合并语义"""

    def test_single_field(self, mgr: ConfigManager):
        """更新单个字段"""
        mgr.update({"network": {"proxy": "socks5://localhost:1080"}})
        assert mgr.hot.network.proxy == "socks5://localhost:1080"

    def test_multiple_fields_same_section(self, mgr: ConfigManager):
        """更新同一 section 中的多个字段"""
        mgr.update({"scraping": {"download_resources": [], "crop_poster": False}})
        assert mgr.hot.scraping.download_resources == []
        assert mgr.hot.scraping.crop_poster is False
        # 其他字段保持不变
        assert mgr.hot.scraping.jpeg_quality == 95

    def test_multiple_sections(self, mgr: ConfigManager):
        """跨多个 section 更新字段"""
        mgr.update(
            {
                "network": {"proxy": "http://proxy:8080"},
                "worker": {"concurrency": 8},
            }
        )
        assert mgr.hot.network.proxy == "http://proxy:8080"
        assert mgr.hot.worker.concurrency == 8

    def test_empty_patch_noop(self, mgr: ConfigManager):
        """空 patch 不产生任何变化"""
        original = mgr.hot.model_dump()
        mgr.update({})
        assert mgr.hot.model_dump() == original

    def test_invalid_value_rejected(self, mgr: ConfigManager):
        """无效值应抛出 ValidationError, 状态保持不变"""
        original_concurrency = mgr.hot.worker.concurrency
        with pytest.raises(ValidationError):
            mgr.update({"worker": {"concurrency": 99}})
        # 更新失败后状态不变
        assert mgr.hot.worker.concurrency == original_concurrency

    def test_type_coercion(self, mgr: ConfigManager):
        """字符串值由 Pydantic 强制转换为正确类型"""
        mgr.update({"worker": {"concurrency": "5"}})
        assert mgr.hot.worker.concurrency == 5
        assert isinstance(mgr.hot.worker.concurrency, int)

    def test_null_clears_optional(self, mgr: ConfigManager):
        """设置 None 可清除 optional 字段"""
        mgr.update({"network": {"proxy": "http://x"}})
        assert mgr.hot.network.proxy == "http://x"
        mgr.update({"network": {"proxy": None}})
        assert mgr.hot.network.proxy is None

    def test_empty_section_noop(self, mgr: ConfigManager):
        """空 section 字典不产生任何变化"""
        original = mgr.hot.model_dump()
        mgr.update({"network": {}})
        assert mgr.hot.model_dump() == original

    def test_sequential_updates_accumulate(self, mgr: ConfigManager):
        """多次顺序更新累积变更"""
        mgr.update({"network": {"proxy": "http://a"}})
        mgr.update({"worker": {"concurrency": 6}})
        mgr.update({"scraping": {"crop_poster": False}})

        assert mgr.hot.network.proxy == "http://a"
        assert mgr.hot.worker.concurrency == 6
        assert mgr.hot.scraping.crop_poster is False

    def test_persists_to_toml(self, mgr: ConfigManager):
        """更新会写入 TOML 文件"""
        mgr.update({"network": {"proxy": "socks5://127.0.0.1:7890"}})

        config_path = mgr.cold.config_path
        assert config_path.exists()

        with open(config_path, "rb") as f:
            data = tomllib.load(f)

        assert data["network"]["proxy"] == "socks5://127.0.0.1:7890"

    def test_unknown_section_ignored(self, mgr: ConfigManager):
        """未知 section 被 Pydantic extra=forbid 拒绝"""
        with pytest.raises(ValidationError):
            mgr.update({"nonexistent_section": {"key": "value"}})


# ---------------------------------------------------------------------------
# ConfigManager.load()
# ---------------------------------------------------------------------------


class TestConfigManagerLoad:
    """ConfigManager.load() - 文件创建, 读取"""

    def test_creates_default_toml_if_missing(self, tmp_path: Path):
        """config.toml 不存在时, 使用默认值创建"""
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        ConfigManager.with_cold(cold)

        config_path = tmp_path / "config.toml"
        assert config_path.exists()

        with open(config_path, "rb") as f:
            data = tomllib.load(f)

        # 默认值不写入 TOML, 因此文件内容应为空
        assert data == {}

    def test_reads_existing_toml(self, tmp_path: Path):
        """从已有 TOML 文件读取配置值"""
        config_path = tmp_path / "config.toml"
        config_path.write_text('[network]\nproxy = "http://myproxy:3128"\n\n[worker]\nconcurrency = 10\n')

        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)

        assert mgr.hot.network.proxy == "http://myproxy:3128"
        assert mgr.hot.worker.concurrency == 10
        # 未指定的字段使用默认值
        assert mgr.hot.scraping.crop_poster is True

    def test_legacy_partial_frozen_dicts_fill_canonical_keys(self, tmp_path: Path):
        """已有 frozen dict 但缺 key 时, 加载后按代码枚举补齐."""
        config_path = tmp_path / "config.toml"
        config_path.write_text(
            "[scraping.site_config.javdb]\n"
            "use_proxy = false\n"
            "\n"
            "[scraping.content_routes]\n"
            'censored = ["javbus"]\n'
            "\n"
            "[scraping.field_language]\n"
            'title = "jp"\n'
        )

        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)
        scraping = mgr.hot.scraping
        defaults = ScrapingConfig()
        assert set(scraping.site_config) == set(SiteName)
        assert scraping.site_config[SiteName.JAVDB].use_proxy is False
        assert scraping.site_config[SiteName.GFRIENDS].use_proxy is True
        assert set(scraping.content_routes) == set(ContentType)
        assert scraping.content_routes[ContentType.CENSORED] == [SiteName.JAVBUS]
        assert scraping.content_routes[ContentType.FC2] == defaults.content_routes[ContentType.FC2]
        assert set(scraping.field_language) == set(defaults.field_language)
        assert scraping.field_language[MetadataField.TITLE] == Language.JP
        assert scraping.field_language[MetadataField.PLOT] == Language.ZH_CN

    def test_legacy_paths_section_dropped(self, tmp_path: Path):
        """旧 TOML 的 [paths] 被忽略, extra=forbid 不因此失败."""
        config_path = tmp_path / "config.toml"
        config_path.write_text('[paths]\nmove_mode = "hardlink"\n\n[worker]\nconcurrency = 4\n')

        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)
        assert mgr.hot.worker.concurrency == 4

    def test_round_trip_preserves_values(self, tmp_path: Path):
        """load → update → load 往返保留所有值"""
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr1 = ConfigManager.with_cold(cold)
        mgr1.update(
            {
                "network": {"proxy": "socks5://roundtrip:1080"},
                "worker": {"concurrency": 7, "poll_interval": 5.0},
                "scraping": {"crop_poster": False},
                "watcher": {"use_polling": True},
            }
        )

        # 从相同路径重新加载
        mgr2 = ConfigManager.with_cold(cold)

        assert mgr2.hot.network.proxy == "socks5://roundtrip:1080"
        assert mgr2.hot.worker.concurrency == 7
        assert mgr2.hot.worker.poll_interval == 5.0
        assert mgr2.hot.scraping.crop_poster is False
        assert mgr2.hot.watcher.use_polling is True


class TestLLMConfig:
    """llm 配置: 自定义提示词的持久化与归一, api_type 的默认值与往返."""

    def test_round_trip_preserves_prompts(self, mgr: ConfigManager):
        mgr.update({"llm": {"system_prompt": "只用中性词汇.", "field_prompts": {"title": "标题不超过 30 字."}}})

        reloaded = ConfigManager.with_cold(mgr.cold)

        assert reloaded.hot.llm.system_prompt == "只用中性词汇."
        assert reloaded.hot.llm.field_prompts == {MetadataField.TITLE: "标题不超过 30 字."}

    def test_clearing_prompts_restores_builtin(self, mgr: ConfigManager):
        mgr.update({"llm": {"system_prompt": "只用中性词汇.", "field_prompts": {"title": "标题不超过 30 字."}}})
        mgr.update({"llm": {"system_prompt": None, "field_prompts": {}}})

        reloaded = ConfigManager.with_cold(mgr.cold)

        assert reloaded.hot.llm.system_prompt is None
        assert reloaded.hot.llm.field_prompts == {}

    def test_blank_prompts_not_persisted(self, mgr: ConfigManager):
        """空白提示词归一为未配置, 配置段回到全默认时不写入 TOML."""
        mgr.update({"llm": {"system_prompt": "   ", "field_prompts": {"plot": "  "}}})

        with open(mgr.cold.config_path, "rb") as f:
            data = tomllib.load(f)

        assert data == {}
        assert mgr.hot.llm.system_prompt is None
        assert mgr.hot.llm.field_prompts == {}

    def test_api_type_default_and_round_trip(self, mgr: ConfigManager):
        """默认 chat 与原先固定走 Chat Completions 的语义一致; 未知协议拒绝."""
        assert mgr.hot.llm.api_type is ApiType.CHAT

        mgr.update({"llm": {"api_type": "anthropic"}})
        assert ConfigManager.with_cold(mgr.cold).hot.llm.api_type is ApiType.ANTHROPIC

        with pytest.raises(ValidationError, match=r"Input should be 'chat', 'response' or 'anthropic'"):
            mgr.update({"llm": {"api_type": "bogus"}})


class TestBskBackendAvailability:
    def test_missing_cli_rejects_global_backend(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)

        with pytest.raises(ValidationError, match="未找到 bsk CLI"):
            BrowserConfig(backend=BrowserBackendName.BSK)
        # 来源级覆盖看不到全局 bsk_path, 只在这一层放行, 运行期再报.
        assert SiteConfig(browser_backend=BrowserBackendName.BSK).browser_backend is BrowserBackendName.BSK

    def test_declared_path_is_enough(self, monkeypatch: pytest.MonkeyPatch, tmp_path):
        fake = tmp_path / "bsk"
        fake.write_text("", encoding="utf-8")
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: None)

        config = BrowserConfig(bsk_path=str(fake), backend=BrowserBackendName.BSK)

        assert config.backend is BrowserBackendName.BSK

    def test_declared_path_must_exist_even_if_path_has_bsk(self, monkeypatch: pytest.MonkeyPatch, tmp_path):
        monkeypatch.setattr("amane.net.bsk.shutil.which", lambda name: "/usr/bin/bsk")

        with pytest.raises(ValidationError, match="未找到 bsk CLI"):
            BrowserConfig(bsk_path=str(tmp_path / "absent"), backend=BrowserBackendName.BSK)


# ---------------------------------------------------------------------------
# 人脸检测后端选择 (P4 任务 2)
# ---------------------------------------------------------------------------


class TestMetadataFaceDetector:
    def test_face_detector_default_yunet(self):
        """face_detector 默认内置 yunet; 字面格式宽松 (点分段插件 id 放行), 非法字符在解析期拒绝."""
        assert MetadataConfig().face_detector == "yunet"
        assert HotSettings().metadata.face_detector == "yunet"

        assert MetadataConfig(face_detector="acme.det").face_detector == "acme.det"
        assert MetadataConfig(face_detector="acme.det-2_3").face_detector == "acme.det-2_3"

        for bad in ("ACME.det", "has space", "lead/slash", ""):
            with pytest.raises(ValidationError, match="face_detector"):
                MetadataConfig(face_detector=bad)


# ---------------------------------------------------------------------------
# 站点冷却秒数 (P1 补遗 任务 2)
# ---------------------------------------------------------------------------


class TestSiteCooldown:
    def test_default_is_zero(self):
        """缺省不冷却: 现状行为不变."""
        assert SiteConfig().cooldown_seconds == 0

    @pytest.mark.parametrize(
        ("value", "error_type"),
        [
            (-0.1, "greater_than_equal"),
            (-1, "greater_than_equal"),
            (3600.1, "less_than_equal"),
            (3601, "less_than_equal"),
        ],
    )
    def test_rejects_out_of_range(self, value: float, error_type: str):
        with pytest.raises(ValidationError) as excinfo:
            SiteConfig.model_validate({"cooldown_seconds": value})
        assert excinfo.value.errors()[0]["type"] == error_type

    @pytest.mark.parametrize("value", [0, 0.5, 3600])
    def test_accepts_range_including_bounds(self, value: float):
        assert SiteConfig.model_validate({"cooldown_seconds": value}).cooldown_seconds == value


# ---------------------------------------------------------------------------
# P5 T1: site_config 键域放宽 (内置 SiteName 补全语义维持 + 合法 namespaced 插件 id 键直通)
# ---------------------------------------------------------------------------


def test_site_config_accepts_plugin_id() -> None:
    """合法 namespaced 插件 id 键 → 校验通过, 值按 SiteConfig 解析 (格式校验口径)."""
    cfg = ScrapingConfig.model_validate(
        {"site_config": {"acme.carib": {"proxy": "socks5://127.0.0.1:1080", "cookie": {"token": "t"}}}}
    )
    site = cfg.site_config.get("acme.carib")
    assert site is not None
    assert site.proxy == "socks5://127.0.0.1:1080"
    assert site.cookie == {"token": "t"}


def test_site_config_plugin_id_survives_completer() -> None:
    """补全校验器: 合法插件 id 键保留, 内置 SiteName 键维持补全, 其余未知键仍丢弃."""
    cfg = ScrapingConfig.model_validate(
        {
            "site_config": {
                "javdb": {"use_proxy": False},
                "acme.carib": {"rate_limit": 1.0},
                "acme.": {"rate_limit": 9.9},
                "gone": {"rate_limit": 9.9},
            }
        }
    )
    assert set(cfg.site_config) == {*{str(site) for site in SiteName}, "acme.carib"}
    assert cfg.site_config[SiteName.JAVDB].use_proxy is False
    assert cfg.site_config["acme.carib"].rate_limit == 1.0


@pytest.mark.parametrize(
    ("payload", "invalid"),
    [
        pytest.param({"proxy": "127.0.0.1:1080"}, True, id="proxy-without-scheme"),
        pytest.param({"rate_limit": 0.05}, True, id="rate-limit-below-floor"),
        pytest.param({"cooldown_seconds": -1}, True, id="cooldown-negative"),
        pytest.param({"use_browser": "sometimes"}, True, id="browser-mode-unknown"),
        pytest.param({"cookie": "token=1"}, True, id="cookie-not-dict"),
        pytest.param({"proxy": "   "}, False, id="proxy-blank-normalized"),
        pytest.param({"cookie": {"token": "t"}}, False, id="cookie-dict-ok"),
        pytest.param({"cooldown_seconds": 3600}, False, id="cooldown-bound-ok"),
    ],
)
def test_site_config_model_boundaries(payload: dict[str, Any], invalid: bool) -> None:
    """SiteConfig 参数边界沿用既有校验, 在合法插件 id 键下同样生效."""
    if invalid:
        with pytest.raises(ValidationError):
            ScrapingConfig.model_validate({"site_config": {"acme.carib": payload}})
        return
    cfg = ScrapingConfig.model_validate({"site_config": {"acme.carib": payload}})
    assert cfg.site_config["acme.carib"] == SiteConfig.model_validate(payload)


def test_site_config_plugin_key_value_is_copied() -> None:
    """插件 id 键的值与调用方对象不共享引用 (与内置键同口径).

    ``SiteConfig`` 未 frozen (cookie 字典可原地改), 直传原值会让用户传入对象与内部配置互相影响.
    """
    source = SiteConfig(cookie={"token": "t"})
    cfg = ScrapingConfig.model_validate({"site_config": {"acme.carib": source}})

    stored = cfg.site_config["acme.carib"]
    assert stored is not source
    stored.cookie["token"] = "mutated"

    assert source.cookie == {"token": "t"}, "内部配置不得改写调用方传入的对象"


def test_site_config_builtin_key_value_is_copied() -> None:
    """内置键与插件 id 键同口径: 值与调用方对象不共享引用."""
    source = SiteConfig(cookie={"token": "t"})
    cfg = ScrapingConfig.model_validate({"site_config": {"javdb": source}})

    stored = cfg.site_config["javdb"]
    assert stored is not source
    stored.cookie["token"] = "mutated"

    assert source.cookie == {"token": "t"}, "内部配置不得改写调用方传入的对象"


def test_site_config_plugin_key_value_isolated_from_builtin_key() -> None:
    """同名插件 id 键与内置键的值互不共享 cookie 字典."""
    cfg = ScrapingConfig.model_validate(
        {"site_config": {"javdb": {"cookie": {"token": "t"}}, "acme.carib": {"cookie": {"token": "t"}}}}
    )

    assert cfg.site_config["javdb"].cookie is not cfg.site_config["acme.carib"].cookie


def test_changed_site_config_keys_detects_actual_changes() -> None:
    """changed_site_config_keys: 只报实际改动的键 (前端按整段回传, 未编辑的键原样返回)."""
    hot = HotSettings.model_validate(
        {"scraping": {"site_config": {"javdb": {"use_proxy": False}, "acme.carib": {"rate_limit": 1.0}}}}
    )
    manager = ConfigManager(cold=ColdSettings(), hot=hot)

    unchanged = manager.changed_site_config_keys(
        {"scraping": {"site_config": {"javdb": {"use_proxy": False}, "acme.carib": {"rate_limit": 1.0}}}}
    )
    assert unchanged == ()

    changed = manager.changed_site_config_keys(
        {"scraping": {"site_config": {"javdb": {"use_proxy": True}, "acme.carib": {"rate_limit": 1.0}}}}
    )
    assert changed == ("javdb",)

    added = manager.changed_site_config_keys({"scraping": {"site_config": {"acme.new": {}}}})
    assert added == ("acme.new",)


def test_changed_site_config_keys_ignores_other_sections() -> None:
    """本次不触及 site_config (改别的 section) → 无写入键."""
    hot = HotSettings()
    manager = ConfigManager(cold=ColdSettings(), hot=hot)

    assert manager.changed_site_config_keys({"network": {"timeout": 20.0}}) == ()
    assert manager.changed_site_config_keys({"scraping": {"crop_poster": False}}) == ()


# ---------------------------------------------------------------------------
# 畸形代理不得让服务起不来 (P1-01)
# ---------------------------------------------------------------------------


class TestMalformedProxySurvivability:
    """畸形全局代理: 服务必须仍能启动, 且实例不会因它进入不可自愈状态.

    背景: `httpx.AsyncClient(proxy=...)` 在构造时校验代理地址, 畸形值会让网络栈构建失败.
    若配置加载期不丢弃它, 一份手误的配置文件就能让实例 BOOT FAILED.
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "192.168.50.68:6789",  # 无协议
            "http://u:p@host：8080",  # 全角冒号
            "http://u:p@host:99999",  # 端口越界
        ],
    )
    def test_malformed_proxy_dropped_at_load(self, tmp_path: Path, proxy: str):
        """加载期把畸形代理降为未配置, 而不是抛错."""
        config_path = tmp_path / "config.toml"
        config_path.write_text(f'[network]\nproxy = "{proxy}"\n', encoding="utf-8")
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)

        assert mgr.hot.network.proxy is None

    def test_malformed_proxy_in_file_does_not_block_startup(self, tmp_path: Path):
        """含畸形代理的 config.toml 必须能加载完 —— 加载期就是启动期的配置解析."""
        config_path = tmp_path / "config.toml"
        config_path.write_text('[network]\nproxy = "192.168.50.68:6789"\n', encoding="utf-8")
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)

        # 网络栈用这个值构建 httpx 客户端; 畸形值已被丢弃, 因此构造不会抛
        from amane.net.http import RateLimiters, WebClient

        client = WebClient(proxy=mgr.hot.network.proxy, limiters=RateLimiters())
        assert client is not None

    def test_valid_proxy_kept(self, tmp_path: Path):
        """合法代理不受影响 —— 丢弃不能误伤."""
        config_path = tmp_path / "config.toml"
        config_path.write_text('[network]\nproxy = "http://192.168.50.68:6789"\n', encoding="utf-8")
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)

        assert mgr.hot.network.proxy == "http://192.168.50.68:6789"


class TestProxyStartupSurvivability:
    """畸形全局代理不得让**服务启动**失败.

    上一轮的用例只验证了 `HotSettings.model_validate` 通过, 站不到启动这一层 ——
    而真正炸的是启动时构造的播放客户端 (httpx 只认 http/https/socks5/socks5h).
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "socks4://127.0.0.1:1080",  # 只被 curl_cffi 支持, httpx 不认
            "socks4a://127.0.0.1:1080",
            "ftp://127.0.0.1:1080",
            "ws://127.0.0.1:1080",
            "192.168.50.68:6789",  # 无协议
            "http://u:p@host：8080",  # 全角冒号
            "http://u:p@host:99999",  # 端口越界
        ],
    )
    def test_service_starts_with_malformed_proxy(self, tmp_path: Path, proxy: str):
        """含畸形代理的 config.toml 必须能完整启动服务."""
        import asyncio

        from amane.app.bootstrap import start_app

        (tmp_path / "config.toml").write_text(f'[network]\nproxy = "{proxy}"\n', encoding="utf-8")

        async def _boot() -> None:
            with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
                session = await start_app()
                await session.aclose()

        asyncio.run(_boot())

    @pytest.mark.parametrize("proxy", ["http://127.0.0.1:7890", "socks5://127.0.0.1:1080"])
    def test_valid_proxy_survives_startup(self, tmp_path: Path, proxy: str):
        """合法代理不受影响 —— 降级不能误伤."""
        import asyncio

        from amane.app.bootstrap import start_app

        (tmp_path / "config.toml").write_text(f'[network]\nproxy = "{proxy}"\n', encoding="utf-8")

        async def _boot() -> None:
            with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
                session = await start_app()
                await session.aclose()

        asyncio.run(_boot())


class TestProxyControlCharacterSurvivability:
    """主机名含控制字符的全局代理: 服务必须仍能启动.

    `urlsplit` 会把 host 里的控制字符**剥掉**, 于是 `http://ho\\nst:1080` 看着完全正常;
    而 httpx 拿**原串**构造代理, 遇控制字符直接抛 `InvalidURL` —— 差异在**启动期**暴露,
    那时服务已经在启动流程里了.
    """

    @pytest.mark.parametrize(("char", "escaped"), _CONTROL_CHAR_PROXIES)
    def test_service_starts_with_control_char_in_host(self, tmp_path: Path, char: str, escaped: str):
        """主机名含控制字符的 config.toml 必须能完整启动服务."""
        import asyncio

        from amane.app.bootstrap import start_app

        (tmp_path / "config.toml").write_text(f'[network]\nproxy = "http://ho{escaped}st:1080"\n', encoding="utf-8")

        async def _boot() -> None:
            with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
                session = await start_app()
                await session.aclose()

        asyncio.run(_boot())

    @pytest.mark.parametrize(("char", "escaped"), _CONTROL_CHAR_PROXIES)
    def test_control_char_proxy_dropped_at_load(self, tmp_path: Path, char: str, escaped: str):
        """加载期把这类值降为未配置."""
        (tmp_path / "config.toml").write_text(f'[network]\nproxy = "http://ho{escaped}st:1080"\n', encoding="utf-8")
        with patch.dict(os.environ, {"AMANE_DATA_DIR": str(tmp_path)}, clear=False):
            cold = ColdSettings()

        mgr = ConfigManager.with_cold(cold)

        assert mgr.hot.network.proxy is None

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://127.0.0.1:7890",
            "socks5://127.0.0.1:1080",
            "socks5h://127.0.0.1:1080",
            "http://user:pass@10.0.0.1:1080",
            "http://[::1]:1080",
            "HTTP://HOST:1080",
            "http://host:1080/path?q=1",
        ],
    )
    def test_valid_proxies_survive_control_char_check(self, proxy: str):
        """判定改用消费端的规则后, 常见形态不能被误伤."""
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy == proxy


class TestProxyCurlAcceptance:
    """抓取栈 (libcurl) 不接受的代理地址必须在配置层就被拦住.

    libcurl 的语法要求比 httpx2 严: password 含 ``@``、host 含空格或特殊字符等, httpx2 全都
    接受, libcurl 则直接拒收 (``curl: (5) Unsupported proxy syntax``). 只问 httpx2 会放过
    一批"保存成功但抓取必然失败"的地址.
    """

    @pytest.mark.parametrize("proxy", _CURL_REJECTED_PROXIES)
    def test_site_proxy_rejected_at_save(self, proxy: str):
        """站点代理保存时拒收 (严格校验)."""
        with pytest.raises(ValidationError):
            SiteConfig.model_validate({"proxy": proxy})

    @pytest.mark.parametrize("proxy", _CURL_REJECTED_PROXIES)
    def test_global_proxy_dropped_at_load(self, proxy: str):
        """全局代理加载期降为未配置 (不拒绝整份配置)."""
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy is None

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://127.0.0.1:1080",
            "socks5://127.0.0.1:1080",
            "http://user:pass@10.0.0.1:1080",
            "http://[::1]:1080",
        ],
    )
    def test_usable_proxies_survive(self, proxy: str):
        """合法地址不受影响 —— 降级与拒绝都不能误伤."""
        assert SiteConfig.model_validate({"proxy": proxy}).proxy == proxy
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy == proxy

    def test_socks4_survives_site_proxy_only(self):
        """socks4 只被抓取栈接受: 站点代理可用, 全局代理不可 (播放栈不认它).

        两条判定各自的协议集不同, 这里分开断言.
        """
        proxy = "socks4://127.0.0.1:1080"
        assert SiteConfig.model_validate({"proxy": proxy}).proxy == proxy
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy is None

    def test_unreachable_proxy_still_accepted(self):
        """代理主机此刻不可达**不是**配置错误: 地址合法, 只是这台代理离线.

        把它算作不可用会让"代理暂时离线"的实例连配置都保存不了.
        """
        proxy = "http://nonexistent-host-xyz.invalid:8080"
        assert SiteConfig.model_validate({"proxy": proxy}).proxy == proxy
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy == proxy


class TestGlobalProxySchemeSetIsExplicit:
    """全局代理的协议集必须**显式**判定, 不寄望于 httpx2 当前恰好只认这几个.

    httpx2 的接受集是它的实现细节, 随版本可能变. 若哪天它开始接受 socks4, 少了显式判定
    就会让"播放侧不认的协议"混进全局代理, 而播放客户端是在**启动时**构造的 —— 那会让服务
    起不来.
    """

    def test_scheme_set_is_pinned_independently_of_httpx(self, monkeypatch: pytest.MonkeyPatch):
        """即便 httpx2 接受一切, 全局代理也只放行交集内的协议."""
        monkeypatch.setattr("amane.config.manager.proxy_accepted_by_httpx", lambda _proxy: True, raising=True)
        monkeypatch.setattr("amane.config.manager.proxy_accepted_by_curl", lambda _proxy: True, raising=True)

        for scheme in ("http", "https", "socks5", "socks5h"):
            proxy = f"{scheme}://127.0.0.1:1080"
            assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy == proxy

        for scheme in ("socks4", "socks4a", "ftp", "ws"):
            proxy = f"{scheme}://127.0.0.1:1080"
            assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy is None

    def test_scheme_set_matches_documented_intersection(self):
        """交集集就是两个栈都支持的那几个 —— 文档与代码同源."""
        from amane.config.manager import _PROXY_SCHEMES

        assert frozenset({"http", "https", "socks5", "socks5h"}) == _PROXY_SCHEMES
        assert _PROXY_SCHEMES < _CURL_PROXY_SCHEMES


class TestSiteProxyControlCharacter:
    """站点代理必须拒主机名里的畸形字符.

    libcurl 对这些字符是**静默剥离**而不是报错: ``ho\\x00st`` 实际连 ``ho``,
    ``local\\u200bhost`` 实际连 ``localhost`` (零宽空格 / 零宽连接符 / BOM / 软连字符这类
    格式字符是复制粘贴时极容易带进来的). 后果不是"抓取失败", 而是**流量走错出口** ——
    比失败更坏.

    判定用 ``proxy_host_accepted`` (问 httpx2 的 URL 解析): 它对控制字符与非法 IDNA 主机名
    一律拒绝, 而这些字符恰是 libcurl 会静默改写的那一类.
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://ho\x00st:1080",
            "http://ho\nst:1080",
            "http://ho\tst:1080",
            "http://ho\rst:1080",
            # 零宽 / 格式字符: libcurl 静默剥离, httpx2 拒绝
            "http://local\u200bhost:1080",
            "http://lo\ufeffcalhost:1080",
            "http://local\u00adhost:1080",
            "http://local\u2060host:1080",
            "http://local\u034fhost:1080",
            "http://local\u00a0host:1080",
            "http://local\u2028host:1080",
        ],
    )
    def test_site_proxy_rejected(self, proxy: str):
        with pytest.raises(ValidationError):
            SiteConfig.model_validate({"proxy": proxy})

    def test_rejection_message_explains_the_consequence(self):
        """拒绝文案要说清**为什么**被拒.

        "主机名形态不被接受" 只说"写法不对", 用户会以为自己填错了格式; 实际后果是抓取时
        主机名被静默删掉 —— 连到另一台机器. 文案要说得出这一点.
        """
        with pytest.raises(ValidationError, match="静默改写"):
            SiteConfig.model_validate({"proxy": "http://local\u200bhost:1080"})

    def test_curl_rejection_message_names_the_cause(self):
        """被抓取栈拒时, 文案要指出具体原因 (特殊字符 / 口令含空格或 @)."""
        with pytest.raises(ValidationError, match="特殊字符"):
            SiteConfig.model_validate({"proxy": "http://ho|st:8080"})

    def test_password_with_space_is_reported_by_the_curl_gate(self):
        """口令含空格: 主机名形态是好的, 拦它的是 libcurl 那一道."""
        with pytest.raises(ValidationError, match="口令含空格"):
            SiteConfig.model_validate({"proxy": "http://user:pa ss@1.2.3.4:8080"})

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://ho\x00st:1080",
            "http://local\u200bhost:1080",
        ],
    )
    def test_global_proxy_dropped(self, proxy: str):
        """全局代理本就靠 httpx 那道, 这里只作对照."""
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy is None

    @pytest.mark.parametrize(
        "proxy",
        [
            "socks4://127.0.0.1:1080",
            "socks4a://127.0.0.1:1080",
        ],
    )
    def test_socks4_still_accepted(self, proxy: str):
        """防回退: 站点代理**支持** socks4, 判定不能误伤它.

        整体照搬 ``proxy_accepted_by_httpx`` 会因它的协议白名单而拒掉 socks4 ——
        那正是交付方第一版的坑.
        """
        assert SiteConfig.model_validate({"proxy": proxy}).proxy == proxy


class TestSiteProxyPercentEncoding:
    """站点代理的**百分号编码**形态必须与原始形态同判.

    httpx2 判的是字面 (保留 ``%xx`` 转义), libcurl 先解码再规范化 —— 于是
    ``local%E2%80%8Bhost`` 保存成功却连到 ``localhost``. 后果是**流量走错出口**,
    比"抓取失败"更坏.
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://local%E2%80%8Bhost:1080",
            "http://local%EF%BB%BFhost:1080",
            "http://local%C2%ADhost:1080",
            "http://local%E2%81%A0host:1080",
            "http://local%E2%80%8Chost:1080",
            "http://local%E2%80%8Dhost:1080",
            "http://local%E1%A0%8Bhost:1080",
            "http://local%F0%9B%B2%A0host:1080",
            "http://local%C2%A0host:1080",
            "http://local%C2%B7host:1080",
            "http://local%E2%80%A7host:1080",
            "http://local%2Ehost:1080",
            "http://%6Cocalhost:1080",
            "http://127.0.0.1%2eattacker.example:1080",
        ],
    )
    def test_site_proxy_rejected(self, proxy: str):
        with pytest.raises(ValidationError):
            SiteConfig.model_validate({"proxy": proxy})

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://local%E2%80%8Bhost:1080",
            "http://local%2Ehost:1080",
            "http://127.0.0.1%2eattacker.example:1080",
        ],
    )
    def test_global_proxy_dropped(self, proxy: str):
        """全局代理两个栈都走, 走错出口的后果与站点代理一样 —— 故同样丢弃.

        反馈形态不同: 全局代理静默存成"未配置" (不落盘、无提示).
        """
        assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy is None

    def test_global_proxy_host_check_is_not_bypassed_by_consumer_checks(self, monkeypatch: pytest.MonkeyPatch):
        """即便两个消费端的判定都被放行, 主机名形态这一道仍要拦.

        防回退: 少了这一道, 百分号编码形态就会**原样落盘并生效**.
        """
        monkeypatch.setattr("amane.config.manager.proxy_accepted_by_httpx", lambda _proxy: True, raising=True)
        monkeypatch.setattr("amane.config.manager.proxy_accepted_by_curl", lambda _proxy: True, raising=True)

        for proxy in ("http://local%E2%80%8Bhost:1080", "http://local%2Ehost:1080"):
            assert HotSettings.model_validate({"network": {"proxy": proxy}}).network.proxy is None


class TestProxyUseSwitches:
    """按消费方的代理开关: 默认直连, 缺省 false, TOML 往返保留."""

    def test_defaults_are_false(self):
        hot = HotSettings()
        assert hot.llm.use_proxy is False
        assert hot.network.browser.use_proxy is False
        assert hot.network.playback_use_proxy is False
        assert hot.network.release_use_proxy is False

    def test_round_trip_preserves_enabled_switches(self, mgr: ConfigManager):
        mgr.update(
            {
                "llm": {"use_proxy": True},
                "network": {
                    "playback_use_proxy": True,
                    "release_use_proxy": True,
                    "browser": {"use_proxy": True},
                },
            }
        )
        reloaded = ConfigManager.with_cold(mgr.cold)
        assert reloaded.hot.llm.use_proxy is True
        assert reloaded.hot.network.browser.use_proxy is True
        assert reloaded.hot.network.playback_use_proxy is True
        assert reloaded.hot.network.release_use_proxy is True

    @pytest.mark.parametrize(
        ("section", "key"),
        [
            ("llm", "use_proxy"),
            ("network", "playback_use_proxy"),
            ("network", "release_use_proxy"),
        ],
    )
    def test_switches_independent_of_global_proxy(self, section: str, key: str):
        hot = HotSettings.model_validate({section: {key: True}})
        assert hot.network.proxy is None
        assert getattr(getattr(hot, section), key) is True

    @pytest.mark.parametrize("value", ["maybe", 2, []])
    def test_invalid_switch_values_rejected(self, value: object):
        with pytest.raises(ValidationError):
            HotSettings.model_validate({"llm": {"use_proxy": value}})
