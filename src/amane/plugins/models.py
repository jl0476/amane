"""Stable identifiers and descriptors exposed by the Amane source plugin API."""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..enums import ActorGender, SiteName

SourceId = str

PLUGIN_API_VERSION = "2"
_SUPPORTED_API_VERSIONS = ("1", "2")
_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

RESERVED_SOURCE_NAMESPACES = frozenset({"amane", "plugin", "official", "builtin"})
_BLOCKED_NAMESPACES = RESERVED_SOURCE_NAMESPACES | frozenset(SiteName)

#: v1 契约面 (SourceCapability 值): 新能力 (actor/poster) 与扩展家族对声明 "1" 的插件不可见.
_V1_CAPABILITY_VALUES = frozenset({"film_metadata", "playback"})


def validate_external_source_id(source_id: str) -> str:
    """Require a third-party source id of the form ``namespace.local``.

    Official / in-tree sources stay single-segment (``javdb``). Third-party
    drop-ins must declare a developer namespace so they cannot squat builtin names
    or the reserved words ``amane`` / ``plugin`` / ``official`` / ``builtin``.
    """
    parts = source_id.split(".")
    if len(parts) < 2 or not all(_SEGMENT_RE.fullmatch(part) for part in parts):
        raise ValueError("third-party source id must be namespace.local using lowercase letters, digits, '_' or '-'")
    namespace = parts[0]
    if namespace in _BLOCKED_NAMESPACES:
        raise ValueError(f"source namespace {namespace!r} is reserved")
    return source_id


def is_external_source_id(source_id: str) -> bool:
    """Return whether ``source_id`` is a well-formed third-party namespaced id."""
    try:
        validate_external_source_id(source_id)
    except ValueError:
        return False
    return True


class SourceCapability(StrEnum):
    """Capabilities understood by the core source pipeline."""

    FILM_METADATA = "film_metadata"
    ACTOR_PROFILE = "actor_profile"
    ACTOR_IMAGE = "actor_image"
    PLAYBACK = "playback"
    POSTER_SOURCE = "poster_source"


class ExtensionKind(StrEnum):
    """Non-source extension kinds (API v2).

    ``ExtensionDescriptor.kind`` is a plain string so a plugin built for a newer
    host can declare kinds this host does not know yet: discovery downgrades
    unknown values to an ignored entry with a warning.
    """

    ORGANIZE_STRATEGY = "organize_strategy"
    TEMPLATE_PLACEHOLDER = "template_placeholder"
    WATERMARK_STYLE = "watermark_style"
    FACE_DETECTOR = "face_detector"


class SourceTrait(StrEnum):
    """Source-declared behavior switches the host reads to schedule or call a source.

    Unknown values are ignored with a warning, so a plugin may declare values added by a
    newer host. Distinct from ``SourceCapability``: this says how the host calls the
    source, not what the source provides.
    """

    # 依赖前序来源的聚合结果: 排第二段执行, 收到只读 ``partial_result``.
    # 单层依赖: 同段来源彼此不可见, 不支持来源之间互相声明依赖.
    NEEDS_PARTIAL = "needs_partial"
    # 消费 ``FetchOptions.language``: 聚合按 (来源, 语言) 展开获取节点.
    MULTI_LANGUAGE = "multi_language"
    # 刮削前按需计算 oshash, 经 ``SearchQuery.file_hash`` 传入.
    USES_FILE_HASH = "uses_file_hash"


class SourceDescriptor(BaseModel):
    """Stable, serializable description of a metadata source."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: SourceId = Field(description="Stable source identifier")
    name: str = Field(description="Human-readable source name")
    version: str = "builtin"
    api_version: str = PLUGIN_API_VERSION
    capabilities: frozenset[str] = frozenset({SourceCapability.FILM_METADATA})
    content_types: frozenset[str] = frozenset()
    metadata_fields: frozenset[str] = frozenset()
    languages: frozenset[str] = frozenset()
    urls: tuple[str, ...] = ()
    traits: frozenset[str] = frozenset()
    """行为开关, 取值见 ``SourceTrait``; 未知取值被忽略, 允许插件先声明宿主后续新增的值."""
    rate_limit: float | None = Field(default=None, ge=0.1, le=100)
    genders: frozenset[ActorGender] | None = None
    """演员源的性别声明 (API v2). ``None``/空 = 任何性别请求都参与 (含 UNKNOWN);
    非 None 时请求性别须在集合内, UNKNOWN 仅当同时含 FEMALE 与 MALE 才参与.
    与 ``actor/site_coverage.py::site_allows_actor_gender`` 的现状语义不同 (见设计 §4.1)."""

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not _SOURCE_ID_RE.fullmatch(value):
            raise ValueError(
                "source id must contain only lowercase letters, digits, '.', '_' or '-' "
                "and start with a letter or digit"
            )
        return value

    @field_validator("name")
    @classmethod
    def _non_empty_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source name must not be empty")
        return value

    def supports(self, capability: SourceCapability) -> bool:
        """Return whether the source advertises a core capability."""
        return capability in self.capabilities


class ExtensionDescriptor(BaseModel):
    """Stable description of one non-source extension contributed by a plugin (API v2).

    身份 = ``(id, kind)``: ``id`` 必须等于所属插件的 drop-in 目录名, 每插件每 kind 至多
    一个. ``kind`` 是宿主解释的字符串 (取值见 ``ExtensionKind``); 未知取值由发现期
    降级为忽略 (warning), 不阻断加载.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: SourceId = Field(description="Owning plugin id; must equal the drop-in directory name")
    version: str = "builtin"
    api_version: str = PLUGIN_API_VERSION
    kind: str = Field(description="ExtensionKind value; unknown values are ignored with a warning")
    summary: str = ""

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not _SOURCE_ID_RE.fullmatch(value):
            raise ValueError(
                "extension id must contain only lowercase letters, digits, '.', '_' or '-' "
                "and start with a letter or digit"
            )
        return value


class PluginConfig(BaseModel):
    """Persisted configuration envelope for one external plugin."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    config: dict[str, object] = Field(default_factory=dict)


class PluginOrigin(BaseModel):
    """On-disk identity of a discovered source drop-in."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plugin_id: str
    path: str
    module: str
