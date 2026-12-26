import contextlib
import importlib
import os
import re
import tempfile
import tomllib
from copy import copy
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import tomli_w
from jinja2.sandbox import SandboxedEnvironment
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_serializer, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import make_url

from ..crawlers.actor.sites.wikipedia import WIKI_LANGUAGES
from ..crawlers.site_roles import (
    ACTOR_IMAGE_SITES,
    ACTOR_PROFILE_SITES,
    FILM_METADATA_SITES,
    assert_sites_allowed,
    site_list_schema,
    site_list_value_schema,
    validate_actor_site_list,
)
from ..crawlers.sites.official import Manufacturer
from ..enums import (
    BUILTIN_FACE_DETECTOR,
    ApiType,
    BrowserBackendName,
    BrowserMode,
    CropStrategy,
    DownloadableResource,
    Language,
    LinkMode,
    MetadataField,
    SiteName,
    WatermarkCorner,
    WatermarkKind,
)
from ..library.rules import DEFAULT_SUBTITLE_EXTENSIONS
from ..net.bsk import resolve_bsk_path
from ..net.egress import proxy_accepted_by_curl, proxy_accepted_by_httpx, proxy_host_accepted
from ..organize.path_templates import VIDEO_TEMPLATE_DEFAULT
from ..parsing import ContentType
from ..plugins.models import PluginConfig, is_external_source_id
from ..sr import SrPreset
from ..utils.model import kv

SAFE_DIRS_ALLOW_ALL: Literal["ALLOW_ALL"] = "ALLOW_ALL"

LANG_METADATA_FIELD_SET: frozenset[MetadataField] = frozenset(
    {
        MetadataField.TITLE,
        MetadataField.PLOT,
        MetadataField.ACTORS,
        MetadataField.DIRECTORS,
        MetadataField.TAGS,
        MetadataField.SERIES,
        MetadataField.PUBLISHER,
        MetadataField.STUDIO,
    }
)

# json_schema_extra 需要 JsonValue 兼容类型, 使用 list[Any] 避免 pyright invariance 问题
_SITES_WITH_API_TOKEN: list[Any] = [SiteName.THEPORNDB]
# 当前只有维基消费该字段, 因此只在该站点卡片展示; 其它来源要使用时去掉此项即可.
_SITES_WITH_LANGUAGES: list[Any] = [SiteName.WIKIPEDIA]


def _languages_schema(schema: dict[str, Any]) -> None:
    """items 是站点间共用的一份取值集合, 收窄到维基支持的词条语言; 展示由 x-visible-keys 逐站点控制."""
    schema["items"] = {"type": "string", "enum": list(WIKI_LANGUAGES)}
    schema["x-ordered"] = True
    schema["x-visible-keys"] = _SITES_WITH_LANGUAGES


#: 各内容类型默认有序路由 (资格真值 + 该类型默认字段优先级).
_DEFAULT_CONTENT_ROUTES: dict[ContentType, list[SiteName]] = {
    ContentType.CENSORED: [
        SiteName.DMM,
        SiteName.JAVDB,
        SiteName.JAVBUS,
        SiteName.OFFICIAL,
    ],
    ContentType.UNCENSORED: [
        SiteName.JAVDB,
        SiteName.JAVBUS,
        SiteName.AVSOX,
        SiteName.FREEJAVBT,
        SiteName.ONEPONDO,
        SiteName.CARIBBEANCOM,
        SiteName.TENMUSUME,
        SiteName.PACOPACOMAMA,
        SiteName.MURAMURA,
        SiteName.H4610,
        SiteName.C0930,
        SiteName.H0930,
        SiteName.HEYZO,
    ],
    ContentType.FC2: [
        SiteName.JAVDB,
        SiteName.FC2PPVDB,
        SiteName.FC2,
        SiteName.FREEJAVBT,
        SiteName.AIRAV,
    ],
    ContentType.CHINESE: [
        SiteName.IQQTV,
        SiteName.JAVDB,
        SiteName.AIRAV,
        SiteName.FREEJAVBT,
    ],
    ContentType.AMATEUR: [
        SiteName.MGSTAGE,
        SiteName.DMM,
        SiteName.JAVDB,
        SiteName.JAVBUS,
    ],
    ContentType.WESTERN: [
        SiteName.THEPORNDB,
        SiteName.JAVDB,
        SiteName.FREEJAVBT,
    ],
    ContentType.HENTAI: [
        SiteName.GETCHU,
        SiteName.DMM,
        SiteName.JAVDB,
    ],
}


class R18Config(BaseModel):
    """放 Hot: 修改 dsn 经 AppRuntime.apply_rebuild() 重建只读引擎. 未配置 dsn 时整个数据源禁用.
    定时导入不在此节, 须经 Schedule API 创建 r18_import.
    """

    dsn: str | None = None
    """超级用户连接串, 须具备 CREATEDB/CREATEROLE. 为空 = 禁用 r18 (爬虫返回 None, 导入任务报错跳过)."""

    db_name: str = "r18dev"
    """导入先灌临时库, 校验通过后原子换名为此名."""

    read_user: str = "r18dev_readonly"
    """运行时查询使用的只读角色; 导入器自动创建并授权."""

    read_password: str = "r18dev_readonly"
    """仅本机连接, 仍不应留默认值用于公网暴露的 PG."""

    read_timeout: int = Field(default=30, ge=1, le=600)
    """只读角色 statement_timeout (秒)."""

    download_url: str | None = None
    """dump 归档下载地址. 为空 = 不自动导入."""

    psql_path: str = "psql"
    """导入 dump 经由子进程 ``psql -f``; 容器须带 postgresql-client."""

    @property
    def enabled(self) -> bool:
        return bool(self.dsn)

    def admin_url(self, database: str | None = None, *, async_mode: bool = True) -> str:
        """复用 dsn 的 host/port/凭据, 只替换目标库. ``database=None`` 时连 dsn 自带库或 postgres."""
        if not self.dsn:
            raise ValueError("r18.dsn 未配置")
        url = make_url(self.dsn)
        if not async_mode:
            url = url.set(drivername="postgresql")
        elif "+" not in url.drivername:
            url = url.set(drivername="postgresql+asyncpg")
        if database is not None:
            url = url.set(database=database)
        elif not url.database:
            url = url.set(database="postgres")
        return url.render_as_string(hide_password=False)

    def read_url(self, *, async_mode: bool = True) -> str:
        """指向已导入的 db_name; 运行时查询使用."""
        if not self.dsn:
            raise ValueError("r18.dsn 未配置")
        drivername = "postgresql+asyncpg" if async_mode else "postgresql"
        return (
            make_url(self.dsn)
            .set(
                drivername=drivername,
                username=self.read_user,
                password=self.read_password,
                database=self.db_name,
            )
            .render_as_string(hide_password=False)
        )


class ColdSettings(BaseSettings):
    """仅从环境变量加载; 运行时不可更改, 须重启才生效."""

    model_config = SettingsConfigDict(env_prefix="AMANE_", env_file=(".env.dev", ".env"), env_file_encoding="utf-8")

    data_dir: Path = Path("./data")

    log_dir: Path = Path("./logs")

    safe_dirs: list[Path] | Literal["ALLOW_ALL"] | None = None
    """逗号分隔路径. 整值 ``ALLOW_ALL`` 关闭边界; 未设置时从 library 路径推导."""

    test_log: bool = False
    """AMANE_TEST_LOG=1 时启用随机日志发射器."""

    token: str | None = None
    """``off`` 显式关闭; 为空时自动生成并持久化到 data_dir/token."""

    image_token: str | None = None
    """``off`` 显式关闭; 为空时自动生成并持久化到 data_dir/image_token. 只用于资源端点."""

    trusted_origins: Annotated[list[str], NoDecode] = []
    """cookie 写请求缺少 Sec-Fetch-Site 时信任的来源 (AMANE_TRUSTED_ORIGINS, 逗号分隔).
    为空时信任开发默认 (:5173); 非空则替换开发默认."""

    cors_origins: Annotated[list[str], NoDecode] = []
    """token 关闭时允许的跨源来源 (AMANE_CORS_ORIGINS, 逗号分隔). 为空则不放开 CORS, 只服务同源页面."""

    supervised: bool = False
    """为真时挂载重启端点 (AMANE_SUPERVISED=1)."""

    update_url: str | None = None
    """覆盖 GitHub /releases/latest. 空 = 官方 API."""

    @field_validator("trusted_origins", "cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, v: object) -> list[str]:
        """逗号分隔的 ``scheme://host[:port]``; 规范化后保存, 非法值拒绝启动."""
        if v is None:
            return []
        parts = v.split(",") if isinstance(v, str) else v
        if not isinstance(parts, (list, tuple)):
            raise ValueError(f"来源列表格式无效: {v!r}")
        origins: list[str] = []
        for item in parts:
            if not isinstance(item, str) or not item.strip():
                continue
            parsed = urlsplit(item.strip())
            if (
                parsed.scheme.lower() not in {"http", "https"}
                or not parsed.netloc
                or parsed.path not in ("", "/")
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"来源须形如 scheme://host[:port]: {item!r}")
            origins.append(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
        return origins

    @field_validator("update_url", mode="before")
    @classmethod
    def _empty_update_url(cls, v: object) -> object:
        if v == "":
            return None
        return v

    @field_validator("safe_dirs", mode="before")
    @classmethod
    def _parse_safe_dirs(cls, v: object) -> list[Path] | Literal["ALLOW_ALL"] | None:
        """逗号分隔路径; 整段 ``ALLOW_ALL`` 为关闭边界的哨兵 (大小写敏感, 不可混在路径列表里)."""
        if v is None:
            return None
        if isinstance(v, str):
            stripped = v.strip()
            if stripped == SAFE_DIRS_ALLOW_ALL:
                return SAFE_DIRS_ALLOW_ALL
            parts = [p.strip() for p in v.split(",") if p.strip()]
            return [Path(p) for p in parts] if parts else None
        if isinstance(v, (list, tuple)):
            paths: list[Path] = []
            for item in v:
                if isinstance(item, Path):
                    paths.append(item)
                elif isinstance(item, str):
                    paths.append(Path(item))
                else:
                    raise ValueError(f"Invalid AMANE_SAFE_DIRS item: {item!r}")
            return paths
        raise ValueError(f"Invalid AMANE_SAFE_DIRS value: {v!r}")

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.toml"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "amane.db"


_CURL_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks4a", "socks5", "socks5h"})
"""curl (抓取栈) 接受的代理协议; 地址必须带协议, 否则无法区分 http 与 socks."""

_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
"""全局代理可用的协议 = **两个出站栈的交集**.

抓取走 curl_cffi (支持 socks4/socks4a), 播放走 httpx (不支持) —— 而播放客户端在**启动时**
构造, 所以只被其中一个栈接受的 scheme 会让服务起不来 (httpx 抛 ``Unknown scheme for proxy
URL``). 声明一个用不了的协议没有意义, 故全局代理只保留两边都支持的.

站点代理只作用于抓取, 不受此限 —— 见 ``SiteConfig.proxy``.

这一集合**显式判定**, 不寄望于 httpx2 当前恰好只认这四个: 消费端的接受集是 httpx2 的
实现细节, 随版本可能变; 显式钉住才能在它变时立刻发现差异.
"""


def _proxy_hint(schemes: frozenset[str]) -> str:
    """代理地址的报错文案. 协议清单必须与**该校验器实际接受的集合**一致."""
    return f"代理地址必须带协议, 形如 socks5://127.0.0.1:1080; 支持的协议: {', '.join(sorted(schemes))}"


_CURL_PROXY_HINT = _proxy_hint(_CURL_PROXY_SCHEMES)
"""站点代理的文案: 站点代理只走抓取, 故列出 curl 接受的全部协议."""


def _validate_proxy_url(value: str | None) -> str | None:
    """严格校验站点代理地址; 空白归一为未配置.

    `urlsplit` 拒绝的字符串 (全角冒号 / 未闭合 IPv6) 与非法端口同样视为非法.
    站点代理只走抓取 (libcurl), 因此还要问 libcurl 能不能用这个地址 —— 它的语法要求比
    httpx2 严, 只问 httpx2 会放过一批"保存成功但抓取必然失败"的地址.

    同时拒主机名里的畸形字符: libcurl 对它们是**静默剥离**而不是报错 (``ho\\x00st`` 实际连
    ``ho``, ``local\\u200bhost`` 实际连 ``localhost``) —— 那会让流量走错出口, 比"抓取失败"
    更坏. 这里用 ``proxy_host_accepted`` (只判主机名形态, 不管协议): 不能用
    ``proxy_accepted_by_httpx``, 它带协议白名单 (不认 socks4), 而站点代理**支持** socks4.
    """
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        parsed = urlsplit(text)
        hostname = parsed.hostname
        _ = parsed.port  # 非法端口在此抛错
    except ValueError as exc:
        raise ValueError(f"{_CURL_PROXY_HINT} (当前值无法解析: {exc})") from None
    if parsed.scheme not in _CURL_PROXY_SCHEMES or not hostname:
        raise ValueError(_CURL_PROXY_HINT)
    if not proxy_host_accepted(text):
        # 文案要说清**为什么**: 用户看到"形态不被接受"会以为写法不对, 而这些字符的后果是
        # 抓取时被静默删掉 (或压根连不上) —— 不是他以为的"格式没写对".
        raise ValueError(
            f"{_CURL_PROXY_HINT} (当前值的主机名含抓取时会静默改写或直接拒绝的字符: 控制字符、零宽字符、空格或百分号编码)"
        )
    if not proxy_accepted_by_curl(text):
        raise ValueError(f"{_CURL_PROXY_HINT} (当前值不被抓取栈接受: 主机名含特殊字符, 或口令含空格或 @)")
    return text


class SiteConfig(BaseModel):
    base_url: str | None = None
    use_proxy: bool = True
    """``False`` 表示该站点的域名直连: 站点代理与全局代理都不使用."""
    proxy: str | None = None
    """该站点的专用代理; 留空使用 ``network.proxy``."""
    use_browser: BrowserMode = BrowserMode.AUTO
    """浏览器策略. ``prefer`` 先用浏览器、失败回退直连 (两条传输路径互为备份); ``auto`` 先直连,
    首次命中 Cloudflare 挑战或传输层失败后该来源改用浏览器 (进程内记忆, 重启归零); ``always``
    一律渲染; ``off`` 一律直连. 后端由 ``network.browser.backend`` 决定."""
    browser_backend: BrowserBackendName | None = Field(default=None, json_schema_extra={"x-hidden": True})
    """覆盖 ``network.browser.backend``; 仅在改用浏览器后生效, ``off`` 表示该来源禁用浏览器."""
    cookie: dict[str, str] = {}
    user_agent: str | None = Field(default=None, min_length=1)
    """该来源的 User-Agent 覆写.

    缺省用请求栈的浏览器指纹 UA; 部分站点按 UA 判别 (对 macOS UA 返回空壳页), 这类站点
    需要在此给出可用的 UA.
    """

    @field_validator("proxy")
    @classmethod
    def _validate_proxy(cls, v: str | None) -> str | None:
        return _validate_proxy_url(v)

    @field_validator("use_browser", mode="before")
    @classmethod
    def _migrate_use_browser_bool(cls, v: object) -> object:
        """旧布尔值: true → always, false → off."""
        if v is True:
            return BrowserMode.ALWAYS
        if v is False:
            return BrowserMode.OFF
        return v

    @field_validator("browser_backend")
    @classmethod
    def _override_engine_available(cls, v: BrowserBackendName | None) -> BrowserBackendName | None:
        return None if v is None else _require_browser_engine(v, strict=False)

    api_token: str | None = Field(default=None, json_schema_extra={"x-visible-keys": _SITES_WITH_API_TOKEN})
    official_routes: dict[str, Manufacturer] = Field(
        default_factory=dict, json_schema_extra={"x-visible-keys": [SiteName.OFFICIAL]}
    )
    """OfficialCrawler 的番号前缀→域名路由."""

    rate_limit: float | None = Field(default=2, ge=0.1, le=100)
    """req/s. 全局 network.rate_limits 有此站点域名时全局优先."""

    cooldown_seconds: float = Field(default=0, ge=0, le=3600)
    """同 host 请求的串行冷却秒数. 0 表示不冷却; 只来自站点配置, 不受 network.rate_limits 影响."""

    languages: list[str] = Field(
        default_factory=lambda: list(WIKI_LANGUAGES),
        json_schema_extra=_languages_schema,
        description="词条语言优先级, 依序取第一个有正文的词条",
    )
    """座位对全部来源通用 (名称不绑定维基), 当前取值集合来自维基支持的词条版本.

    只决定取哪一版维基词条正文, 不减少 Wikidata 的检索语言; 留空则回退默认优先级; 只有 WikipediaActorCrawler 读取.
    """

    @field_validator("languages")
    @classmethod
    def _supported_languages(cls, v: list[str], info: ValidationInfo) -> list[str]:
        languages = list(dict.fromkeys(v))
        if not languages:
            msg = f"{info.field_name} 至少要保留一种语言"
            raise ValueError(msg)
        unsupported = [lang for lang in languages if lang not in WIKI_LANGUAGES]
        if unsupported:
            msg = f"{info.field_name} 不支持 {', '.join(unsupported)}; 可选: {', '.join(WIKI_LANGUAGES)}"
            raise ValueError(msg)
        return languages


class ScrapingConfig(BaseModel):
    download_resources: list[DownloadableResource] = Field(
        default_factory=lambda: [r for r in DownloadableResource if r != DownloadableResource.trailer],
        description="刮削时自动下载到 Resource 目录的资源类型",
    )
    crop_poster: bool = True
    """仅有码与无码从封面自动裁切生成海报."""

    poster_ratio: float = Field(default=0.7, ge=0.3, le=1.0)
    """海报裁剪宽高比 (w/h). 从封面右侧裁剪生成海报. 默认 0.7 (贴近常见 379x538 / 高清海报)."""

    poster_crop_skip_ratio: float = Field(default=0.9, ge=0.5, le=1.0)
    """海报裁剪跳过阈值. 当 poster 候选高度已达 thumb 高度的此比例以上时, 视为候选够用, 不再从 thumb 裁剪
    (裁剪有错位风险, 非必要不做). 默认 0.9."""

    jpeg_quality: int = Field(default=95, ge=50, le=100, json_schema_extra={"x-hidden": True})

    content_routes: dict[ContentType, list[str]] = Field(
        default_factory=lambda: {ct: [str(site) for site in _DEFAULT_CONTENT_ROUTES.get(ct, [])] for ct in ContentType},
        json_schema_extra=kv(
            {
                "x-frozen-keys": True,
                **{f"v-{k}": v for k, v in site_list_value_schema(FILM_METADATA_SITES, ordered=True).items()},
            }
        ),
    )
    """该类型实际请求的站点 ⊆ 此表; field_priority 只在表内重排."""

    field_priority: dict[MetadataField, list[str]] = Field(
        default_factory=dict,
        json_schema_extra=kv(
            {
                "v-default": [],
                **{f"v-{k}": v for k, v in site_list_value_schema(FILM_METADATA_SITES, ordered=True).items()},
            }
        ),
    )
    """只写需要提前尝试的站点. 与该类型 content_routes 求交后前置; 不在路由中的站无效."""

    field_blacklist: dict[MetadataField, list[str]] = Field(
        default_factory=dict,
        json_schema_extra=kv(
            {
                "v-default": [],
                **{f"v-{k}": v for k, v in site_list_value_schema(FILM_METADATA_SITES, ordered=False).items()},
            }
        ),
    )
    """该字段取值时跳过这些站点. 编译时从该字段链上剔除; 不在路由中的站无效."""

    field_language: dict[MetadataField, Language] = Field(
        default_factory=lambda: {f: Language.ZH_CN for f in MetadataField if f in LANG_METADATA_FIELD_SET},
        json_schema_extra={"x-frozen-keys": True},
    )

    site_config: dict[str, SiteConfig] = Field(
        default_factory=lambda: {str(site): SiteConfig() for site in SiteName},
        json_schema_extra={"x-frozen-keys": True},
    )
    """含影片站与演员站."""

    @field_validator("content_routes", mode="before")
    @classmethod
    def _complete_content_routes(cls, v: Any) -> Any:
        return _complete_frozen_dict(
            v, {ct: [str(site) for site in _DEFAULT_CONTENT_ROUTES.get(ct, [])] for ct in ContentType}
        )

    @field_validator("field_language", mode="before")
    @classmethod
    def _complete_field_language(cls, v: Any) -> Any:
        return _complete_frozen_dict(v, {f: Language.ZH_CN for f in MetadataField if f in LANG_METADATA_FIELD_SET})

    @field_validator("site_config", mode="before")
    @classmethod
    def _complete_site_config(cls, v: Any) -> Any:
        """键域 = 内置 SiteName ∪ 合法 namespaced 插件 id: 内置键维持补全语义, 合法插件 id 键保留直通
        (插件源 per-source 网络策略), 其余未知键丢弃. 插件 id 的存在性/启用性由
        plugins/manager.py::validate_hot_settings 分层校验."""
        if not isinstance(v, dict):
            return v
        normalized = {_site_value(key): val for key, val in v.items()}
        builtin = _complete_frozen_dict(normalized, {str(site): {} for site in SiteName})
        plugin_keys = {key: val for key, val in normalized.items() if is_external_source_id(key)}
        return {**_copy_site_config_values(builtin), **_copy_site_config_values(plugin_keys)}

    @field_validator("field_priority")
    @classmethod
    def _film_field_priority(cls, v: dict[MetadataField, list[str]]) -> dict[MetadataField, list[str]]:
        return _validate_film_field_map(v, prefix="field_priority")

    @field_validator("field_blacklist")
    @classmethod
    def _film_field_blacklist(cls, v: dict[MetadataField, list[str]]) -> dict[MetadataField, list[str]]:
        return _validate_film_field_map(v, prefix="field_blacklist")

    @field_validator("content_routes")
    @classmethod
    def _film_content_routes(cls, v: dict[ContentType, list[str]]) -> dict[ContentType, list[str]]:
        allowed = frozenset(FILM_METADATA_SITES)
        for ct, sites in v.items():
            assert_sites_allowed(sites, allowed, field=f"content_routes.{ct}", allow_external=True)
        return v

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_fields(cls, data: Any) -> Any:
        """丢弃已移除的 skip_existing / write_nfo / debug_capture."""
        if isinstance(data, dict):
            data.pop("skip_existing", None)
            data.pop("write_nfo", None)
            data.pop("debug_capture", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_download_flags(cls, data: Any) -> Any:
        """download_thumb / download_extrafanart → download_resources."""
        if not isinstance(data, dict):
            return data
        has_legacy = "download_thumb" in data or "download_extrafanart" in data
        thumb = data.pop("download_thumb", None)
        extra = data.pop("download_extrafanart", None)
        if "download_resources" in data or not has_legacy:
            return data
        resources: list[DownloadableResource] = []
        if thumb is None or thumb:
            resources.extend(
                (
                    DownloadableResource.thumb,
                    DownloadableResource.poster,
                    DownloadableResource.trailer,
                )
            )
        if extra is None or extra:
            resources.append(DownloadableResource.extrafanart)
        data["download_resources"] = resources
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_priority(cls, data: Any) -> Any:
        """default_priority 折叠进 content_routes 顺序; 去掉空 field_priority / field_blacklist."""
        if not isinstance(data, dict):
            return data

        for key in ("field_priority", "field_blacklist"):
            mapping = data.get(key)
            if isinstance(mapping, dict):
                data[key] = {k: v for k, v in mapping.items() if v}

        default_priority = data.pop("default_priority", None)
        if default_priority is None:
            return data

        order = [_site_value(s) for s in default_priority]
        routes = data.get("content_routes")
        if not isinstance(routes, dict):
            routes = {ct: [str(s) for s in sites] for ct, sites in _DEFAULT_CONTENT_ROUTES.items()}

        data["content_routes"] = {ct: _reorder_route(eligible, order) for ct, eligible in routes.items()}
        return data


def _validate_film_field_map(v: dict[MetadataField, list[str]], *, prefix: str) -> dict[MetadataField, list[str]]:
    allowed = frozenset(FILM_METADATA_SITES)
    out: dict[MetadataField, list[str]] = {}
    for field, sites in v.items():
        if not sites:
            continue
        assert_sites_allowed(sites, allowed, field=f"{prefix}.{field}", allow_external=True)
        out[field] = sites
    return out


def _site_value(site: Any) -> str:
    return str(site)


def _complete_frozen_dict(provided: Any, defaults: dict[str, Any]) -> Any:
    """保留已知 key 的用户值, 缺的用 defaults, 未知 key 丢弃."""
    if not isinstance(provided, dict):
        return provided
    overlay = {_site_value(k): val for k, val in provided.items() if _site_value(k) in defaults}
    return {k: overlay[k] if k in overlay else copy(v) for k, v in defaults.items()}


def _copy_site_config_values(values: dict[str, Any]) -> dict[str, Any]:
    """拷贝各键的值: ``SiteConfig`` 未 frozen (cookie 字典可原地改), 与调用方共享引用会让
    用户传入对象与内部配置互相影响. 内置键与插件 id 键同口径.

    ``SiteConfig`` 实例按深拷贝处理 (含 cookie / official_routes / languages); 原始 dict 由
    pydantic 校验时新建模型与嵌套对象, 无需另行拷贝.
    """
    return {
        key: value.model_copy(deep=True) if isinstance(value, SiteConfig) else value for key, value in values.items()
    }


def _reorder_route(eligible: list[Any], order: list[str]) -> list[str]:
    """未出现在 order 里的保原序接上."""
    eligible_vals = [_site_value(s) for s in eligible]
    eligible_set = set(eligible_vals)
    ordered = [s for s in order if s in eligible_set]
    leftover = [s for s in eligible_vals if s not in set(ordered)]
    return ordered + leftover


WatermarkTarget = Literal["thumb", "poster", "fanart"]

#: `targets` 的缺省集合; json_schema_extra 的 default 取其 sorted 视图, 钉住组件层 schema 的顺序.
_DEFAULT_TARGETS: frozenset[WatermarkTarget] = frozenset({"thumb", "poster"})
# json_schema_extra 需要 JsonValue 兼容类型, 使用 list[Any] 避免 pyright invariance 问题
_DEFAULT_TARGETS_JSON: list[Any] = sorted(_DEFAULT_TARGETS)


class WatermarkConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    scale: float = Field(default=0.08, ge=0.03, le=0.25)
    """角标高度 = 图高 × scale."""

    kinds: dict[WatermarkKind, bool] = Field(
        default_factory=lambda: dict.fromkeys(WatermarkKind, True),
        json_schema_extra={"x-frozen-keys": True},
    )
    """逐类开关; false 的相位不取章. 缺 key 补 true; 未知 key 丢弃."""

    corners: dict[WatermarkKind, WatermarkCorner] = Field(
        default_factory=lambda: dict.fromkeys(WatermarkKind, WatermarkCorner.TOP_LEFT),
        json_schema_extra={"x-frozen-keys": True},
    )
    """缺 key 补左上; 未知 key 丢弃; "auto" 字面量归一化为 AUTO (由布局层解析, stack 下 = TOP_LEFT)."""

    layout: Literal["stack", "clockwise"] = "stack"
    """布局模式: stack 同角多枚向内叠; clockwise 按相位顺序轮转四角 (解析规则见 media/images.py::_clockwise_corners)."""

    offset_x: int = Field(default=0, ge=0)
    """pad 落点上向内的像素偏移 (x: 左角向右 / 右角向左)."""

    offset_y: int = Field(default=0, ge=0)
    """pad 落点上向内的像素偏移 (y: 上角向下 / 下角向上)."""

    gap: int | None = Field(default=None, ge=0)
    """同角相邻两枚的间距; None = 自动推导 max(4, target_h // 10)."""

    start: int = Field(default=0, ge=0, le=3)
    """clockwise 的起始角序号 (0=左上 1=右上 2=右下 3=左下); stack 忽略."""

    targets: frozenset[WatermarkTarget] = Field(
        default=_DEFAULT_TARGETS,
        json_schema_extra={"default": _DEFAULT_TARGETS_JSON, "uniqueItems": True},
    )
    """作用目标集合; 集合外的产物不叠水印. fanart 指剧照 (extrafanart) 逐张, 不含 fanart.jpg 副本."""

    @field_serializer("targets", when_used="json")
    def _serialize_targets(self, value: frozenset[WatermarkTarget]) -> list[WatermarkTarget]:
        """JSON 形式按 sorted 输出: frozenset 迭代序随 PYTHONHASHSEED 变化, 该值经上级配置的 schema 默认值进入 openapi.json; 组件层顺序由上方 json_schema_extra 钉住, 此处覆盖嵌套实例默认值与 API 响应."""
        return sorted(value)

    style: str = Field(default="default", pattern=r"^[a-z0-9_-]+$")
    """样式名: 非 default 走 `{data_dir}/watermarks/{style}/` 子目录, default 走旧位置 (media/watermarks::load_stamp 查找链)."""

    resolution_style: str = Field(default="default", pattern=r"^[a-z0-9_-]+$")
    """分辨率相位章 (definition) 的样式位: 与 style 独立, 对齐 MDC-NG 的双样式位."""

    custom_folder: Path | None = None
    """自定义水印目录; 非 None 时完全替代 data_dir 系各级查找 (仅该目录与内置包)."""

    @field_validator("kinds", mode="before")
    @classmethod
    def _complete_kinds(cls, v: Any) -> Any:
        return _complete_frozen_dict(v, dict.fromkeys(WatermarkKind, True))

    @field_validator("corners", mode="before")
    @classmethod
    def _complete_corners(cls, v: Any) -> Any:
        return _complete_frozen_dict(v, dict.fromkeys(WatermarkKind, WatermarkCorner.TOP_LEFT))


def _require_browser_engine(
    backend: BrowserBackendName, *, bsk_path: str | None = None, strict: bool = True
) -> BrowserBackendName:
    """本地引擎不在当前分发时拒绝配置, 不等到启动浏览器才报 ModuleNotFoundError."""
    if backend is BrowserBackendName.BSK:
        # 来源级覆盖看不到全局 bsk_path, 只在这一层放行, 运行期再报.
        if not strict:
            return backend
        if resolve_bsk_path(bsk_path) is None:
            raise ValueError(
                "浏览器后端 bsk 不可用: 未找到 bsk CLI, 请安装 BrowserSkill 并连接浏览器扩展, 或改用 solver"
            )
        return backend
    module = {
        BrowserBackendName.PATCHRIGHT: "patchright",
        BrowserBackendName.CAMOUFOX: "camoufox",
        BrowserBackendName.CDP: "patchright",
    }.get(backend)
    if module is None:
        return backend
    try:
        importlib.import_module(module)
    except ImportError as exc:
        raise ValueError(f"浏览器后端 {backend} 不可用: 当前分发未包含 {module}, 请改用 solver") from exc
    return backend


class BrowserConfig(BaseModel):
    backend: BrowserBackendName = BrowserBackendName.OFF
    bsk_path: str | None = Field(
        default=None,
        json_schema_extra={"x-widget": "PathPicker", "x-path-type": "file"},
    )
    """``bsk`` CLI 的路径; 桌面壳的 PATH 不含登录 shell 条目, 留空时从 PATH 查找."""
    timeout: int = Field(default=30000, ge=5000, le=120000)
    """页面导航默认超时 (毫秒); 单次渲染可覆盖."""
    use_proxy: bool = False
    """仅当 ``network.proxy`` 非空且本开关为真时, 本地浏览器后端 (patchright / camoufox) 经全局代理出站; 默认直连.
    solver / cdp / bsk 后端不受此开关影响."""
    solver_url: str = Field(
        default="http://127.0.0.1:8191",
        pattern=r"^https?://.+",
        json_schema_extra={"x-probe-backend": "solver"},
    )
    """FlareSolverr 兼容服务地址; 仅 ``solver`` 后端使用. 服务不允许暴露到公网.

    设置页可先试再存 (``x-probe-backend``): 探测用填入的地址, 不读也不写已保存值.
    """
    cdp_endpoint: str = Field(
        default="http://127.0.0.1:9222",
        pattern=r"^https?://.+",
        json_schema_extra={"x-probe-backend": "cdp"},
    )
    """远程浏览器的 CDP 端点; 仅 ``cdp`` 后端使用. 端点无鉴权, 不允许暴露到公网.

    设置页可先试再存 (``x-probe-backend``): 探测用填入的地址, 不读也不写已保存值.
    """

    @model_validator(mode="after")
    def _engine_available(self) -> BrowserConfig:
        _require_browser_engine(self.backend, bsk_path=self.bsk_path)
        return self


class NetworkConfig(BaseModel):
    proxy: str | None = None
    """全局代理; 建议带协议 (如 ``http://127.0.0.1:7890``).

    与 ``SiteConfig.proxy`` 不同: 这里**不**因格式问题拒绝保存 —— 配置文件里的一个手误
    不该让服务起不来. 不可用的值在**加载期**降为"未配置" (见 ``_normalize_proxy``).
    """
    playback_use_proxy: bool = False
    """仅当 ``network.proxy`` 非空且本开关为真时, 主机播放反代 ``StreamClient`` 经全局代理出站; 默认直连.
    播放源插件经 ``PluginContext`` 的共享 WebClient 不受此开关控制."""
    release_use_proxy: bool = False
    """仅当 ``network.proxy`` 非空且本开关为真时, 版本检查请求经全局代理出站; 默认直连."""
    timeout: float = Field(default=10.0, ge=5.0, le=300.0)
    max_retries: int = Field(default=2, ge=0, le=10)
    """首次请求之外的重试次数 (``2`` → 最多发 3 次请求); 0 表示不重试. 名字为兼容既有配置保留."""
    max_clients: int = Field(default=50, ge=5, le=500, json_schema_extra={"x-hidden": True})
    browser: BrowserConfig = Field(default_factory=BrowserConfig)

    chunked_threshold: int = Field(default=2 * 1024**2, ge=512 * 1024, le=100 * 1024**2)
    """超过此大小 (字节) 启用分块并发下载."""

    chunk_size: int = Field(default=1 * 1024**2, ge=256 * 1024, le=50 * 1024**2)
    """单个分片的大小 (字节). 分片须能在 ``timeout`` 内下完, 否则每个分片都以超时告终, 重试不改变结果."""

    concurrency: int = Field(default=10, ge=1, le=50)
    """分块下载的最大并行数. 带宽受限时并发越高, 单个分片分到的带宽越低, 越容易撞上 ``timeout``."""
    rate_limits: dict[str, float] = Field(default_factory=dict)
    """优先级高于站点配置."""

    default_rate_limit: float = Field(default=5, ge=0.1, le=100)
    """优先级低于 network.rate_limits 与站点配置."""

    @field_validator("proxy", mode="before")
    @classmethod
    def _normalize_proxy(cls, v: object) -> str | None:
        """加载期丢弃畸形代理, 不因格式问题拒绝整个配置.

        代理格式错误若直接抛错, 服务**起不来** —— 配置文件里的一个手误不该让整个实例不可用.
        这里把无法解析的值降为"未配置"; 用户仍可从日志看到原因, 修好再填.

        判定分四道, 缺一不可 (消费端有**两个**: 抓取的 libcurl 与播放的 httpx2):

        - **端口越界**: ``urlsplit`` 抛错. httpx 构造期不查端口范围, 越界端口要到真正连接时才失败,
          留着它等于把一次手误推迟到出站时;
        - **httpx2 接受**: 用 httpx 自己的规则判定. ``urlsplit`` 会剥掉 host 里的控制字符,
          于是 ``http://ho\\nst:1080`` 看着正常, 而 httpx 拿**原串**构造会抛 ``InvalidURL``
          —— 差异在**启动期**才暴露, 那时服务已经在启动流程里了;
        - **libcurl 接受**: 全局代理也被抓取栈消费, 而 libcurl 的语法要求比 httpx2 严
          (host 含空格 / 特殊字符、password 含 ``@`` 等), 那些地址会被 httpx2 放行却被 libcurl
          拒收 —— 少了这一道, 会留下一批"保存成功但抓取必然失败"的代理;
        - **主机名形态**: 两个消费端对百分号编码形态的解读不同 (httpx2 保留 ``%xx``, libcurl
          先解码), 走错出口比抓取失败更坏, 故与站点代理走同一道.
        """
        if v is None:
            return None
        text = str(v).strip()
        if not text:
            return None
        try:
            parsed = urlsplit(text)
            _ = parsed.port  # 非法端口在此抛错
        except ValueError:
            # 配置层不打日志 (保持纯配置): 畸形值直接丢弃, 代理视为未配置.
            # 用户从"代理没生效"的现象自行排查, 不在这里制造第二处真相.
            return None
        if not parsed.scheme or not parsed.hostname:
            return None
        if parsed.scheme not in _PROXY_SCHEMES:
            return None
        if not proxy_accepted_by_httpx(text) or not proxy_accepted_by_curl(text):
            return None
        # httpx2 与 libcurl 对同一个主机名的解读可能不同 (百分号编码形态): 全局代理两个栈都走,
        # 走错出口的后果与站点代理一样, 故同样要过主机名形态这一道.
        if not proxy_host_accepted(text):
            return None
        return text


class WorkerConfig(BaseModel):
    concurrency: int = Field(default=10, ge=1, le=64)
    poll_interval: float = Field(default=2.0, ge=0.1, le=10, json_schema_extra={"x-hidden": True})
    shutdown_timeout: float = Field(default=0, ge=0, le=120.0, json_schema_extra={"x-hidden": True})


class WatcherConfig(BaseModel):
    use_polling: bool = False
    """轮询观察器代替原生 OS 事件. NAS/NFS、Docker Desktop (macOS)、WSL2 等 inotify 不可靠时启用."""

    debounce_seconds: float = Field(default=3.0, ge=0.5, le=30.0)
    """文件变动后等待此时间再处理, 避免重复触发."""

    media_extensions: list[str] = Field(
        default_factory=lambda: [".mp4", ".mkv", ".avi", ".wmv", ".flv", ".mov", ".ts", ".iso", ".strm"]
    )


class NotificationEndpoint(BaseModel):
    """出站通知端点: 刮削任务终态到达 events 时向 url 发送 HTTP 请求 (MDC webhook 的对应物)."""

    model_config = {"extra": "forbid"}

    name: str = ""
    method: Literal["POST", "GET", "PUT", "PATCH"] = "POST"
    url: str
    """目标 URL; 支持 Jinja2 模板变量 (见 notifications 模板变量表)."""
    events: set[Literal["finished", "failed"]] = {"finished", "failed"}
    """触发事件; SCRAPE 任务到达对应终态时发送."""
    categories: set[ContentType] = set()
    """触发的内容类型过滤; 空集 = 全部."""
    headers: dict[str, str] = Field(default_factory=dict)
    body_template: str | None = None
    """Jinja2 模板; None = 不发送 body. 变量不存在时渲染为空字符串."""
    timeout: float = Field(default=10.0, ge=1.0, le=60.0)
    use_proxy: bool = False
    """出站是否走 network.proxy. 默认直连 —— 通知目标是公网 API, 刮削代理不适用."""

    @field_validator("url")
    @classmethod
    def _url_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("通知 url 不能为空")
        return v.strip()

    @field_validator("body_template")
    @classmethod
    def _template_compiles(cls, v: str | None) -> str | None:
        """非空模板须可被 Jinja2 沙箱编译, 语法错误在保存期拒绝."""
        if v is None:
            return None
        try:
            SandboxedEnvironment(autoescape=False).from_string(v)
        except Exception as exc:
            raise ValueError(f"通知 body 模板语法错误: {exc}") from exc
        return v


class NotificationsConfig(BaseModel):
    """出站通知配置; 刮削任务终态到达时向 endpoints 发送 HTTP 请求."""

    model_config = {"extra": "forbid"}

    enabled: bool = False
    endpoints: list[NotificationEndpoint] = Field(default_factory=list)


class LoggingConfig(BaseModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")
    debug_capture: bool = False
    """打开时每个任务始终落盘 HTTP 响应 body; 关闭时仅任务失败才落盘."""


class SrConfig(BaseModel):
    enabled: bool = False

    max_dim_threshold: int = Field(default=1200, ge=64, le=8192)
    """最长边 max(w,h) 小于此值才超分."""

    max_bytes_threshold: int = Field(default=2 * 1024**2, ge=64 * 1024, le=64 * 1024**2)
    preset: SrPreset = SrPreset.WAIFU_PHOTO_2X
    output_format: Literal["jpg", "png", "webp"] = "jpg"
    tta: bool = Field(default=False, json_schema_extra={"x-hidden": True})


PROMPT_MAX_LENGTH = 2000
"""单条提示词长度上限, 避免超长文本撑大 TOML 与设置表单."""

PromptText = Annotated[str, Field(max_length=PROMPT_MAX_LENGTH, json_schema_extra={"x-long": True})]
"""提示词文本框: ``x-long`` 声明多行, 顶层字段与 dict 值共用同一控制符."""


class LLMConfig(BaseModel):
    """凭据放 Hot, 可在 UI 修改并热生效. 与 agent section 隔离."""

    enabled: bool = False
    """关闭时刮削管线跳过翻译步骤."""

    translate_fields: list[MetadataField] = Field(default_factory=lambda: [MetadataField.TITLE, MetadataField.PLOT])
    """当前仅支持文本标量字段 (title/plot)."""

    system_prompt: str | None = Field(default=None, max_length=PROMPT_MAX_LENGTH, json_schema_extra={"x-long": True})
    """自定义 system 提示词的指令部分; 空白等价于未配置, 使用内置.

    可用 ``{target_lang}`` 引用目标语言名; 字段说明与输出约束由 Amane 追加, 不受此值影响.
    """

    field_prompts: dict[MetadataField, PromptText] = Field(default_factory=dict)
    """逐字段覆盖内置字段说明; 值为空白的条目等价于未配置.

    可用 ``{target_lang}`` 引用目标语言名. 未列出的字段使用内置说明.
    """

    api_key: str | None = None
    """为空时即使 enabled 也不翻译."""

    api_type: ApiType = ApiType.CHAT
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    rate_limit: float = Field(default=2.0, ge=0.1, le=100)
    """与站点限速隔离."""
    use_proxy: bool = False
    """仅当 ``network.proxy`` 非空且本开关为真时, LLM 翻译的自建传输客户端经全局代理出站; 默认直连. 不影响智能体."""

    @field_validator("system_prompt")
    @classmethod
    def _blank_system_prompt_is_unset(cls, value: str | None) -> str | None:
        """空白提示词与未配置等价, 避免把空白串写进 TOML."""
        if value is None:
            return None
        return value.strip() or None

    @field_validator("field_prompts")
    @classmethod
    def _blank_field_prompts_are_unset(cls, value: dict[MetadataField, str]) -> dict[MetadataField, str]:
        """空白条目与缺席等价, 与可增减 key 的 dict 编码语义一致."""
        return {field: text.strip() for field, text in value.items() if text.strip()}


class AgentThinkingMode(StrEnum):
    """会话可覆盖; 全局为新建会话的回退默认."""

    OFF = "off"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class AgentConfig(BaseModel):
    """与 llm 翻译 section 分离: 凭据/模型/限速各自独立."""

    api_type: ApiType = ApiType.RESPONSE
    api_key: str | None = None
    base_url: str = "https://api.openai.com/v1"
    """可指向自建/第三方代理; anthropic 须填 Anthropic 端点."""

    model: str = "gpt-4o-mini"
    thinking: AgentThinkingMode | None = None
    """新建会话的回退默认; None 表示不传 thinking. 会话可在 meta 覆盖."""

    max_tokens: int = Field(default=128_000, ge=1)
    """单次回复的输出上限. 超过模型上限时上游拒绝请求."""

    rate_limit: float = Field(default=2.0, ge=0.1, le=100)

    retry_initial_s: float = Field(default=1.0, ge=0.1, le=60.0)
    """请求失败后的首次退避; 此后按固定倍数递增, 且不超过 ``retry_max_s``."""

    retry_max_s: float = Field(default=60.0, ge=1.0, le=600.0)
    """单次退避上限. 重试不设次数上限, 由用户停止回合终止."""

    sql_timeout_ms: int = Field(default=5000, ge=50, le=60_000, json_schema_extra={"x-hidden": True})
    """只读 SQL 执行超时 (毫秒), 不计建连; 到期即中断语句."""

    result_cache_ttl_s: int = Field(default=3600, ge=60, le=86_400, json_schema_extra={"x-hidden": True})
    """过期后按 SQL 重新执行."""

    result_cache_max_entries: int = Field(default=64, ge=1, le=1000, json_schema_extra={"x-hidden": True})
    history_ttl_s: int = Field(default=3600, ge=60, le=86_400, json_schema_extra={"x-hidden": True})
    """逐出后可从 data_dir messages.json 装回."""

    history_max_sessions: int = Field(default=32, ge=1, le=500, json_schema_extra={"x-hidden": True})

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_fields(cls, data: Any) -> Any:
        """丢弃已移除的 enabled / max_retries."""
        if isinstance(data, dict):
            data.pop("enabled", None)
            data.pop("max_retries", None)
        return data


class MediaServerConfig(BaseModel):
    """Emby / Jellyfin 人物推送; url 与 api_key 齐备才启用."""

    kind: Literal["emby", "jellyfin"] = Field(default="jellyfin", description="媒体服务器类型")
    url: str | None = Field(default=None, description="服务器地址, 含协议、端口与可选子路径")
    api_key: str | None = Field(default=None, description="管理员 API Key")
    verify_tls: bool = Field(default=True, description="校验 HTTPS 证书; 自签名证书可关闭")

    @field_validator("url")
    @classmethod
    def _normalize_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        normalized = value.strip().rstrip("/")
        if not normalized.startswith(("http://", "https://")):
            raise ValueError("media_server.url 必须以 http:// 或 https:// 开头")
        return normalized

    @field_validator("api_key")
    @classmethod
    def _normalize_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.api_key)


class ActorScrapingConfig(BaseModel):
    """资料来源顺序填空, 头像来源优先."""

    profile_sites: list[str] = Field(
        default_factory=lambda: [str(site) for site in ACTOR_PROFILE_SITES],
        json_schema_extra=site_list_schema(ACTOR_PROFILE_SITES, ordered=True),
        description="资料来源顺序 (单源字段填空优先级); 内置演员站名或演员源插件的 namespaced id",
    )
    image_sites: list[str] = Field(
        default_factory=lambda: [str(site) for site in ACTOR_IMAGE_SITES],
        json_schema_extra=site_list_schema(ACTOR_IMAGE_SITES, ordered=True),
        description="头像来源顺序 (优先于资料来源附图); 内置头像站名或演员源插件的 namespaced id",
    )
    download_images: bool = True
    auto_scrape: bool = True
    """影片刮削成功后自动入队该片演员的 ACTOR_SCRAPE; 已刮过的 Actor 跳过."""

    auto_push: bool = Field(default=False, description="演员刮削成功后自动将该演员推送到媒体服务器")
    """媒体服务器未配置时静默跳过."""

    gfriends_repo: str = Field(default="https://github.com/gfriends/gfriends", description="gFriends GitHub 仓库 URL")

    @field_validator("profile_sites")
    @classmethod
    def _actor_profile_sites(cls, v: list[str]) -> list[str]:
        return validate_actor_site_list(v, frozenset(ACTOR_PROFILE_SITES), field="profile_sites")

    @field_validator("image_sites")
    @classmethod
    def _actor_image_sites(cls, v: list[str]) -> list[str]:
        return validate_actor_site_list(v, frozenset(ACTOR_IMAGE_SITES), field="image_sites")


class SemanticConfig(BaseModel):
    """封面与剧照语义检索. 模型身份由 ``semantic/models.py`` 的清单决定, 不随配置变化."""

    auto_maintain: bool = Field(default=False, description="条目图片变化后立即增量索引; 打开时视觉模型常驻")


class OrganizeCommonConfig(BaseModel):
    """整理时的覆写策略. 只放本阶段实现的字段."""

    model_config = {"extra": "forbid"}

    overwrite_video: bool = False
    """目标已有视频时覆写源文件; 默认 False 保持现状 (冲突即跳过)."""

    remote_throttle_interval: float = Field(default=0.4, ge=0)
    """网盘落盘令牌桶的放行间隔秒 (media/mounts.py). 0 = 网盘也不限流.

    只对库级 remote_throttle 判定为节流的落盘生效; 本地盘不进闸, 零开销.
    """

    overwrite_image: bool = True
    """目标已有图片产物时是否覆写.

    默认 True —— 现有 `handlers/file.py::_place_library_images` 直接 copy2 写入,
    不判断目标上是否已有产物, 即现状就是覆盖写. 取 True 才能保持既有行为;
    显式设 False 才转为「目标已存在则跳过」.
    """

    strategy: str = ""
    """整理落位策略插件 id; 空 = 内置默认 (设计 §4.6).

    合法值 = 空 ∪ 已启用 ORGANIZE_STRATEGY 扩展插件 id: 用户显式写入按
    plugins/manager.py::validate_hot_settings 的 strict 机制校验; 库级覆盖存
    config_overrides 表, 不经该机制 —— 覆盖值引用失效属运行期失效, warning 后
    交还默认流程, 不阻断整理 (handlers/file.py::_resolve_organize_placement).
    """


class CategoryRule(BaseModel):
    """{category} 占位符的命名规则: pattern 在番号与源路径上 ``re.search``, 按列表序首条命中输出 category."""

    pattern: str
    """匹配番号与源文件路径的正则; 配置期验证可编译, 不可编译即 422."""

    category: str
    """命中时 {category} 的输出值, 允许含路径分隔符 (多级目录)."""

    @field_validator("pattern")
    @classmethod
    def _compilable_pattern(cls, value: str) -> str:
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"category_rules.pattern 不是可编译的正则: {value!r} ({exc})") from exc
        return value

    @field_validator("category")
    @classmethod
    def _non_blank_category(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("category_rules.category 不能为空")
        return value


class NamingConfig(BaseModel):
    """命名模板与语法. 模板类字段与 Library 行一一对应; category_mapping / category_rules 无库行列, 随覆盖层逐库生效."""

    model_config = {"extra": "forbid"}

    syntax: Literal["native", "jinja"] = "native"
    video_template: str = VIDEO_TEMPLATE_DEFAULT
    link_template: str | None = None
    link_mode: LinkMode = LinkMode.STRM
    strm_content_template: str | None = None
    thumb_template: str | None = None
    poster_template: str | None = None
    fanart_template: str | None = None
    extrafanart_template: str | None = None
    extrafanart_name_template: str | None = None
    nfo_template: str | None = None
    trailer_template: str | None = None
    subtitle_template: str | None = None
    subtitle_extensions: list[str] = Field(default_factory=lambda: list(DEFAULT_SUBTITLE_EXTENSIONS))
    write_nfo: bool = True
    copy_resources: list[DownloadableResource] = Field(default_factory=lambda: list(DownloadableResource))
    category_mapping: dict[str, str] = Field(default_factory=dict)
    """ContentType 值 → {category} 输出值的映射; 缺键回退 content_type 枚举值."""

    category_rules: list[CategoryRule] = Field(default_factory=list)
    """{category} 的正则规则, 按列表序首条命中即停; 优先于 category_mapping."""

    @field_validator("category_mapping")
    @classmethod
    def _category_mapping_keys(cls, value: dict[str, str]) -> dict[str, str]:
        """键限定 ContentType 七成员值 (区分大小写), 值非空字符串 (允许含路径分隔符)."""
        allowed = sorted(ct.value for ct in ContentType)
        for key, mapped in value.items():
            if key not in allowed:
                raise ValueError(f"category_mapping 的键必须是 ContentType 值: {key!r}; 可选: {', '.join(allowed)}")
            if not mapped.strip():
                raise ValueError(f"category_mapping 的值不能为空: {key!r}")
        return value


class ActorMappingSourceConfig(BaseModel):
    """单个映射数据源: 拉取地址与启用开关."""

    model_config = {"extra": "forbid"}

    enabled: bool = True
    url: str = ""


class ActorMappingConfig(BaseModel):
    """演员名映射 (规格 actor-name-mapping): 双源自动同步, 展示名归一为简中.

    数据不内置 (源无许可): 启用后在用户实例上拉取 raw XML 调和落库.
    """

    model_config = {"extra": "forbid"}

    enabled: bool = False

    jam: ActorMappingSourceConfig = Field(
        default_factory=lambda: ActorMappingSourceConfig(
            url="https://raw.githubusercontent.com/li-peifeng/Jav-Actors-Mapping/main/actor-mapping.xml"
        )
    )
    mdc: ActorMappingSourceConfig = Field(
        default_factory=lambda: ActorMappingSourceConfig(
            url="https://raw.githubusercontent.com/longyudev/mdcx-new/master/resources/mapping_table/mapping_actor.xml"
        )
    )


class AdditionalTagsConfig(BaseModel):
    """NFO 的动态附加标签 (对齐 MDC 的 additional_tags): 每类一个开关, 打开时写 NFO 那一刻按来源现算.

    值不是预存字符串: 番号前缀 / 演员 / 系列 / 片商 / 发行商取自条目, 分辨率 / 马赛克 / 中字
    取自挂载文件 (由调用方把 ``FileInfo`` 传进 ``write_nfo``). 开关全关是默认 —— 存量输出不变.
    """

    model_config = {"extra": "forbid"}

    serial_name: bool = False
    """番号前缀 tag (``ADN-712`` → ``ADN``); 拆不出前缀 (FC2 等特殊形态) 不写."""

    actors: bool = False
    """演员名 tag, 每个演员一条."""

    resolution: bool = False
    """分辨率 tag, 取文件的分辨率档; 文件无标记不写."""

    mosaic: bool = False
    """马赛克标记 tag (无码 / 破解 / 流出); 只在文件带标记时写, 有码是条目类型不在此列."""

    has_subtitle: bool = False
    """中字 tag, 文件带中字标记 (文件名或同目录字幕) 时写."""

    subtitle_format: str = "中文字幕"
    """中字 tag 的输出文案 (字面值, 无占位符)."""

    series: bool = False
    studio: bool = False
    publisher: bool = False

    series_format: str = "系列: {series}"
    studio_format: str = "片商: {studio}"
    publisher_format: str = "发行: {publisher}"
    """标量字段的输出模板; 占位符以字段名替换, 源为空时整条不写."""

    literal: list[str] = []
    """手工字面标签 (原 ``additional_tags`` 静态列表), 原样写出."""

    @field_validator("series_format", "studio_format", "publisher_format", "subtitle_format")
    @classmethod
    def _formats_non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("附加标签模板不能为空 (不要该 tag 时关对应开关)")
        return value


class NfoConfig(BaseModel):
    """NFO 字段开关. 字段清单与默认值见 3.4.3."""

    model_config = {"extra": "forbid"}

    # 标题类
    title: bool = True
    originaltitle: bool = True
    originaltitle_source: Literal["title", "original"] = "title"
    sorttitle: bool = True
    # 剧情类
    plot: bool = True
    outline: bool = True
    outline_summary: bool = False
    originalplot: bool = False
    # 人物类
    actor: bool = True
    director: bool = True
    # 日期类
    premiered: bool = True
    releasedate: bool = True
    year: bool = True
    # 其它
    num: bool = True
    runtime: bool = True
    votes: bool = False
    score: bool = True
    country: bool = False
    mpaa: bool = True
    mpaa_value: str = "JP-18+"
    customrating: bool = False
    series: bool = True
    set: bool = True
    tag: bool = True
    genre: bool = True
    studio: bool = True
    maker: bool = True
    publisher: bool = True
    label: bool = True
    poster: bool = True
    cover: bool = True
    fanart: bool = True
    trailer: bool = True
    website: bool = False
    external_ids: bool = True
    add_part_to_title: bool = False
    add_translated_by: bool = False
    tagline_format: str | None = None
    title_format: str | None = None
    """标题模板 (占位符 {actor} / {number} / {title}); None = 现行为「番号 空格 标题」.

    对齐 MDC 的 naming.title ("{actor} {number} {title}", 演员在前). 来源缺失的段以空串代入,
    多余空格折叠; 空结果不写标题元素. {actor} 取首位演员.
    """
    set_by_actress: bool = False
    set_by_serial_name: bool = False
    set_by_series: bool = False
    additional_tags: AdditionalTagsConfig = Field(default_factory=AdditionalTagsConfig)

    @field_validator("additional_tags", mode="before")
    @classmethod
    def _migrate_additional_tags(cls, value: object) -> object:
        """旧形状迁移: 旧配置里 ``additional_tags`` 是字面字符串列表, 收进 literal 档."""
        if isinstance(value, list):
            return {"literal": value}
        return value


class MetadataConfig(BaseModel):
    """海报裁剪与缩略图下载策略 (规格 §3.1). 消费方: media.crop 策略解析与刮削图片管线."""

    model_config = {"extra": "forbid"}

    crop_type: dict[ContentType, CropStrategy] = Field(
        default_factory=lambda: {
            ContentType.CENSORED: CropStrategy.RIGHT,
            ContentType.UNCENSORED: CropStrategy.RIGHT,
        }
    )
    """按内容类型的海报裁剪策略; 稀疏覆盖, 缺键回退 media.crop 的缺键矩阵 (censored/uncensored=right, 其余=none)."""

    crop_aspect: Literal["legacy", "emby", "full"] = "legacy"
    """海报产物宽高比: legacy 沿用 ``scraping.poster_ratio`` (含用户自定义值), emby=2/3, full=2.12/3."""

    face_detector: str = Field(default=BUILTIN_FACE_DETECTOR, pattern=r"^[a-z0-9][a-z0-9._-]*$")
    """人脸检测后端 id: 内置 ``"yunet"`` 或声明 FACE_DETECTOR 扩展的插件 id (裁剪派生键随 id 变化).

    正则只约束字面格式; id 的存在性与启用性由插件注册表按调用路径分层校验
    (显式写入 422, 生命周期容忍, 运行期失效降级, 见 plugins/manager.py::validate_hot_settings).
    """

    thumb_download_strategy: Literal["priority", "quality"] = "priority"
    """缩略图候选获取: priority 沿用现状顺序优先, quality 全候选独占临时下载后择优."""

    crop_low_res_height: int | None = None
    """候选质量底线高度阈值; None 为默认态判定 (skip_ratio 短路), 启用时取代 skip_ratio."""

    extra_fanarts_behind_scenes: bool = False
    """整理/物化期把幕后图并入 extrafanart 候选."""


class SubtitleSourceConfig(BaseModel):
    """在线字幕源配置. cookie 仅 avsubtitles 支持, 机翻兜底仅 subtitlecat 支持."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_-]+$")
    kind: Literal["avsubtitles", "subtitlecat"]
    name: str
    enabled: bool = False
    allow_download: bool = False
    """显式允许请求该源的下载端点."""
    use_proxy: bool = True
    rate_limit: float = Field(default=1.0, ge=0.1, le=100)
    cooldown_seconds: int = Field(default=60, ge=0, le=3600)
    quota_cooldown_seconds: int = Field(default=3600, ge=0, le=86400)
    """配额限额页触发后的冷却时长 (仅 avsubtitles 用)."""
    cookie: str | None = None
    """仅 avsubtitles: PHPSESSID 等单行 ASCII, 长度不超过 8192; 空 = 匿名."""
    allow_machine_translated: bool = False
    """仅 subtitlecat: 是否允许站点机翻作为末档兜底."""

    @field_validator("cookie", mode="before")
    @classmethod
    def _normalize_cookie(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("cookie 必须是字符串")
        text = value.strip()
        if not text:
            return None
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in text):
            raise ValueError("cookie 不能包含控制字符")
        if not text.isascii():
            raise ValueError("cookie 只能包含 ASCII 字符")
        if len(text) > 8192:
            raise ValueError("cookie 长度不能超过 8192 字符")
        return text

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> SubtitleSourceConfig:
        if self.cookie is not None and self.kind != "avsubtitles":
            raise ValueError(f"cookie 仅 avsubtitles 来源可配置 (kind={self.kind!r})")
        if self.allow_machine_translated and self.kind != "subtitlecat":
            raise ValueError(f"allow_machine_translated 仅 subtitlecat 来源可用 (kind={self.kind!r})")
        return self


class SubtitleConfig(BaseModel):
    """在线字幕源与翻译策略. sources 列表整体替换, id 与 kind 一一对应."""

    model_config = ConfigDict(extra="forbid")

    sources: list[SubtitleSourceConfig] = Field(
        default_factory=lambda: [
            SubtitleSourceConfig(
                id="avsubtitles",
                kind="avsubtitles",
                name="AVSubtitles",
                enabled=False,
                allow_download=False,
                use_proxy=True,
            ),
            SubtitleSourceConfig(
                id="subtitlecat",
                kind="subtitlecat",
                name="SubtitleCat",
                enabled=False,
                allow_download=True,
                use_proxy=True,
            ),
        ]
    )
    translate_foreign_subtitles: bool = False
    language_preference: Literal[Language.ZH_CN, Language.ZH_TW] = Language.ZH_CN
    existing_policy: Literal["skip", "overwrite"] = "skip"

    @field_validator("sources")
    @classmethod
    def _validate_sources(cls, value: list[SubtitleSourceConfig]) -> list[SubtitleSourceConfig]:
        seen_ids: set[str] = set()
        seen_kinds: set[str] = set()
        for source in value:
            if source.id in seen_ids:
                raise ValueError(f"subtitle.sources 的 id 重复: {source.id!r}")
            if source.kind in seen_kinds:
                raise ValueError(f"subtitle.sources 的 kind 重复: {source.kind!r}")
            if source.id != source.kind:
                raise ValueError(f"subtitle.sources 的 id 必须与 kind 一致: id={source.id!r}, kind={source.kind!r}")
            seen_ids.add(source.id)
            seen_kinds.add(source.kind)
        return value


class HotSettings(BaseModel):
    """运行时可更新, 持久化到 TOML. extra=forbid, 未知字段须校验失败."""

    model_config = {"extra": "forbid"}

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_sections(cls, data: Any) -> Any:
        """丢弃已移除的 paths section."""
        if isinstance(data, dict):
            data.pop("paths", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_debug_capture(cls, data: Any) -> Any:
        """scraping.debug_capture → logging.debug_capture."""
        if not isinstance(data, dict):
            return data
        scraping = data.get("scraping")
        if not isinstance(scraping, dict) or "debug_capture" not in scraping:
            return data
        flag = scraping.pop("debug_capture")
        logging = data.get("logging")
        if not isinstance(logging, dict):
            logging = {}
            data["logging"] = logging
        logging.setdefault("debug_capture", flag)
        return data

    @model_validator(mode="before")
    @classmethod
    def _migrate_browser_timeout(cls, data: Any) -> Any:
        """network.browser_timeout → network.browser.timeout."""
        if not isinstance(data, dict):
            return data
        network = data.get("network")
        if not isinstance(network, dict) or "browser_timeout" not in network:
            return data
        timeout = network.pop("browser_timeout")
        browser = network.get("browser")
        if not isinstance(browser, dict):
            browser = {}
            network["browser"] = browser
        browser.setdefault("timeout", timeout)
        return data

    scraping: ScrapingConfig = ScrapingConfig()
    common: OrganizeCommonConfig = OrganizeCommonConfig()
    naming: NamingConfig = NamingConfig()
    nfo: NfoConfig = NfoConfig()
    metadata: MetadataConfig = MetadataConfig()
    subtitle: SubtitleConfig = SubtitleConfig()
    media_server: MediaServerConfig = MediaServerConfig()
    actor_scraping: ActorScrapingConfig = ActorScrapingConfig()
    agent: AgentConfig = AgentConfig()
    network: NetworkConfig = NetworkConfig()
    sr: SrConfig = SrConfig()
    semantic: SemanticConfig = SemanticConfig()
    watermark: WatermarkConfig = WatermarkConfig()
    actor_mapping: ActorMappingConfig = ActorMappingConfig()
    notifications: NotificationsConfig = NotificationsConfig()
    llm: LLMConfig = LLMConfig()
    r18: R18Config = R18Config()
    watcher: WatcherConfig = WatcherConfig()
    worker: WorkerConfig = WorkerConfig()
    logging: LoggingConfig = LoggingConfig()
    plugins: dict[str, PluginConfig] = Field(default_factory=dict, json_schema_extra={"x-hidden": True})


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """仅两层. patch 中有而 base 中没有的 key 一并纳入."""
    result = {}
    for key in base:
        if key in patch and isinstance(base[key], dict) and isinstance(patch[key], dict):
            result[key] = {**base[key], **patch[key]}
        elif key in patch:
            result[key] = patch[key]
        else:
            result[key] = base[key]
    for key in patch:
        if key not in result:
            result[key] = patch[key]
    return result


class ConfigManager:
    """热重载配置. 加载优先级: TOML 文件值 > 代码默认值."""

    def __init__(self, cold: ColdSettings, hot: HotSettings) -> None:
        self._cold = cold
        self._hot = hot

    @property
    def cold(self) -> ColdSettings:
        return self._cold

    @property
    def hot(self) -> HotSettings:
        return self._hot

    @classmethod
    def with_cold(cls, cold: ColdSettings | None = None) -> ConfigManager:
        """TOML 不存在时写入默认文件再加载."""
        if cold is None:
            cold = ColdSettings()

        config_path = cold.config_path

        if config_path.exists():
            with open(config_path, "rb") as f:
                toml_data = tomllib.load(f)
        else:
            toml_data = {}
            config_path.parent.mkdir(parents=True, exist_ok=True)
            default_content = HotSettings().model_dump(mode="json", exclude_none=True, exclude_defaults=True)
            cls._write_toml(config_path, default_content)

        hot = HotSettings(**toml_data)

        return cls(cold=cold, hot=hot)

    def replace(self, hot: HotSettings, *, persist: bool = True) -> None:
        """整体替换当前配置 (回滚用).

        与 :meth:`update` 的差别: update 是**合并**补丁, replace 是**替换**全部字段.
        回滚必须用 replace —— 合并语义下, 改动前的快照里那些"等于默认值"的字段
        (``exclude_unset`` 不含它们) 不会覆盖回改动后的坏值, 界面说"已回滚"而内存没回滚.
        """
        if persist:
            self._persist(hot)
        self._hot = hot

    def update(self, patch: HotSettings | dict, *, persist: bool = True) -> None:
        """校验通过后持久化并交换引用. 校验失败不改动当前配置.

        ``persist=False`` 只换内存引用, 不写盘 —— 调用方用于「先重建、成功后再落盘」的顺序:
        重建失败时磁盘上仍是旧配置, 下次启动不会因为一份起不来的配置而 BOOT FAILED.
        落盘由调用方在重建成功后显式调 :meth:`persist_current`.
        """
        if isinstance(patch, HotSettings):
            patch = patch.model_dump(exclude_unset=True)
        if not patch:
            return

        new_hot = self.preview(patch)

        if persist:
            self._persist(new_hot)
        self._hot = new_hot

    def persist_current(self) -> None:
        """把当前内存配置落盘 (配合 ``update(persist=False)``: 重建成功后再写)."""
        self._persist(self._hot)

    def preview(self, patch: HotSettings | dict) -> HotSettings:
        """校验补丁但不持久化, 也不改动当前配置."""
        if isinstance(patch, HotSettings):
            patch = patch.model_dump(exclude_unset=True)
        if not patch:
            return self._hot.model_copy(deep=True)
        current = self._hot.model_dump()
        merged = _deep_merge(current, patch)
        return HotSettings(**merged)

    def changed_site_config_keys(self, patch: HotSettings | dict) -> tuple[str, ...]:
        """本次补丁实际改动的 ``scraping.site_config`` 键.

        ``site_config`` 是全量 dict (前端按整段回传), patch 里列出的键不等于本次改动的键:
        未编辑的键原样回传, 不应参与「本次写入」的引用校验 (否则插件卸载后的残留键会阻塞
        无关写入). 只有取值与当前配置不同的键算改动; 删除的键不在 patch 里, 不参与判定
        (删除残留键本就该放行).
        """
        if isinstance(patch, HotSettings):
            patch = patch.model_dump(exclude_unset=True)
        if not isinstance(patch, dict):
            return ()
        scraping = patch.get("scraping")
        if not isinstance(scraping, dict):
            return ()
        site_config = scraping.get("site_config")
        if not isinstance(site_config, dict):
            return ()

        current = self._hot.scraping.site_config
        changed: list[str] = []
        for key, value in site_config.items():
            name = str(key)
            existing = current.get(name)
            if existing is None or existing != SiteConfig.model_validate(value):
                changed.append(name)
        return tuple(changed)

    def _persist(self, hot: HotSettings) -> None:
        """临时文件 + os.replace."""
        config_path = self._cold.config_path
        config_path.parent.mkdir(parents=True, exist_ok=True)

        data = hot.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        self._write_toml(config_path, data)

    @staticmethod
    def _write_toml(path: Path, data: dict[str, dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)

        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".config_", suffix=".toml.tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                tomli_w.dump(data, f)
            Path(tmp_path).replace(path)
        except BaseException:
            with contextlib.suppress(OSError):
                Path(tmp_path).unlink()
            raise
