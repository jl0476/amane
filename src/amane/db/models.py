from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, NoReturn

from sqlalchemy import Boolean, Column, Index, String, Text, UniqueConstraint, exists, func, or_, text
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import JSON, Field, SQLModel, col, select

from ..enums import (
    ActorGender,
    DownloadableResource,
    LibraryAutomation,
    LibraryIngest,
    LinkMode,
    MoveMode,
    OrganizeJournalPhase,
    RemoteThrottleMode,
)
from ..library import (
    DEFAULT_SUBTITLE_EXTENSIONS,
    DEFAULT_TRAILER_PATTERN,
    BlacklistPattern,
    MinFileSize,
    SubtitleExtensions,
    TrailerPattern,
)
from ..organize.path_templates import VIDEO_TEMPLATE_DEFAULT, ExtrafanartNameTemplate, PathTemplate
from ..organize.strm_content import StrmContentTemplate
from ..parsing import VR_TAGS, ContentType, Mosaic, RuleKind, is_vr


def _utcnow() -> datetime:
    return datetime.now(UTC)


class MediaFileStatus(StrEnum):
    PENDING = "pending"
    SCRAPED = "scraped"
    FAILED = "failed"
    SKIP = "skip"


class TaskType(StrEnum):
    SCRAPE = "scrape"
    ORGANIZE = "organize"
    REFRESH = "refresh"
    CLEANUP = "cleanup"
    UPSCALE = "upscale"
    R18_IMPORT = "r18_import"
    ACTOR_SCRAPE = "actor_scrape"
    RESCRAPE = "rescrape"
    SCAN_INVALID = "scan_invalid"
    DELETE = "delete"
    SEMANTIC_INDEX = "semantic_index"
    SEMANTIC_BENCHMARK = "semantic_benchmark"
    ACTOR_PUSH = "actor_push"
    ACTOR_MAPPING_SYNC = "actor_mapping_sync"
    SUBTITLE_FETCH = "subtitle_fetch"


class RoutineType(StrEnum):
    CLEANUP = "cleanup"
    UPSCALE = "upscale"
    R18_IMPORT = "r18_import"
    RESCRAPE = "rescrape"
    SEMANTIC_INDEX = "semantic_index"
    ACTOR_MAPPING_SYNC = "actor_mapping_sync"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class FeedItemState(StrEnum):
    ACTIVE = "active"
    IGNORED = "ignored"
    ALL = "all"


class FeedItemReadState(StrEnum):
    UNREAD = "unread"
    READ = "read"
    ALL = "all"


# 列表排序字段显式枚举, 禁止 getattr 反射任意列名; 未映射的枚举值须在 repository 报错.


class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


class MetadataSortField(StrEnum):
    NUMBER = "number"
    TITLE = "title"
    STUDIO = "studio"
    RELEASE = "release"
    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"
    FILE_COUNT = "file_count"
    SCORE = "score"


class MediaSortField(StrEnum):
    NUMBER = "number"
    PATH = "path"
    STATUS = "status"
    SIZE = "size"
    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"


class TaskSortField(StrEnum):
    TYPE = "type"
    STATUS = "status"
    PRIORITY = "priority"
    CREATED_AT = "created_at"
    STARTED_AT = "started_at"
    FINISHED_AT = "finished_at"


class FacetSortField(StrEnum):
    NAME = "name"
    COUNT = "count"


class ActorSortField(StrEnum):
    NAME = "name"
    COUNT = "count"
    UPDATED_AT = "updated_at"
    HAS_IMAGE = "has_image"
    BIRTHDAY = "birthday"
    HEIGHT = "height"
    BUST = "bust"
    WAIST = "waist"
    HIP = "hip"
    CUP = "cup"


class FacetKind(StrEnum):
    ACTOR = "actor"
    DIRECTOR = "director"
    TAG = "tag"
    STUDIO = "studio"
    PUBLISHER = "publisher"
    SERIES = "series"
    USER_TAG = "user_tag"


class FacetRuleAction(StrEnum):
    ALIAS = "alias"
    BLOCK = "block"


# 可写 FacetRule 的 kind (与刮削投影对应; user_tag 硬删, 不进规则表).
SCRAPE_FACET_KINDS: frozenset[FacetKind] = frozenset(
    {
        FacetKind.ACTOR,
        FacetKind.DIRECTOR,
        FacetKind.TAG,
        FacetKind.STUDIO,
        FacetKind.PUBLISHER,
        FacetKind.SERIES,
    }
)


class _HasSubtitleProperty(property):
    """``MediaFile.has_subtitle`` 的实现, 只允许实例访问.

    类属性访问得到的是描述符本身, 与布尔值比较恒不相等: 该名字写进 SQL 表达式
    (例如 ``MediaFile.has_subtitle == True``) 不报错, 会静默编译出 ``WHERE false`` 并返回空集.
    因此比较与真值判断直接报错, 该误用无法静默通过; SQL 判定中字一律用 ``has_subtitle_predicate()``.
    """

    __hash__ = property.__hash__

    def _reject(self) -> NoReturn:
        raise TypeError("MediaFile.has_subtitle 只可用于实例; SQL 判定请用 has_subtitle_predicate()")

    def __eq__(self, other: object) -> bool:
        self._reject()

    def __ne__(self, other: object) -> bool:
        self._reject()

    def __bool__(self) -> bool:
        self._reject()


class MediaFile(SQLModel, table=True):
    __tablename__ = "media_files"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    # 库内身份为 NFC. 写入与按路径查找只经 Repository (`nfc_path`).
    path: str = Field(unique=True, nullable=False, index=True)
    oshash: str | None = None
    size: int | None = None
    duration: float | None = None
    codec: str | None = None
    number: str | None = Field(default=None, index=True)
    status: MediaFileStatus = Field(default=MediaFileStatus.PENDING, index=True)
    # 链接落盘位置 (link_template 渲染结果): 整理写入链接成功后落库, 不随模板重渲染改写.
    # 读取侧在链接文件已不存在时按无链接处理, 不改写该列 (规格 3.4.4).
    link_path: str | None = None
    # 文件相位: path 的投影, 随 path 写入/更新; 不进对外 PATCH.
    mosaic: Mosaic | None = Field(default=None, index=True)
    #: 文件名带中字标记, 只由 path 派生.
    has_subtitle_in_name: bool = Field(default=False, sa_column=Column(Boolean, nullable=False, index=True))
    #: 同目录存在库 `subtitle_extensions` 命中的字幕; 登记 / 换 path / 库扫描时重新检查. 整理落盘时
    #: 作为 `parse_file_info` 的 `has_external_subtitle` 入参并入文件相位.
    has_external_subtitle: bool = Field(default=False, index=True)
    definition: str | None = Field(default=None, index=True)
    metadata_id: int | None = Field(default=None, foreign_key="metadata.id", index=True)
    library_id: int = Field(foreign_key="libraries.id", index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    @_HasSubtitleProperty
    def has_subtitle(self) -> bool:
        """文件名标记与同目录字幕命中任一即真."""
        return self.has_subtitle_in_name or self.has_external_subtitle


def has_subtitle_predicate() -> ColumnElement[bool]:
    """`MediaFile.has_subtitle` 的 SQL 等价式: 文件名标记或同目录字幕命中.

    判定中字的查询与筛选一律走这里, 与实例属性口径必须一致.
    """
    return or_(col(MediaFile.has_subtitle_in_name).is_(True), col(MediaFile.has_external_subtitle).is_(True))


class OrganizeJournal(SQLModel, table=True):
    """覆写操作日志 (规格 3.4.2): 阶段 A 独立提交, 行删除只在恢复动作全部成功后.

    分派与前置检查见 `handlers/file.py::execute_file_operations`, 协议本体见
    `organize/overwrite.py::overwrite_target`, 恢复矩阵见 `organize/overwrite.py::recover_journal`.

    ``source_file_id`` / ``target_file_id`` 只是线索不是身份: SQLite 无 ``AUTOINCREMENT``,
    删除最大 rowid 后新行会复用该 id. 恢复一律按 (path, oshash, size) 指纹三字段全等复验;
    阶段 A 现场补算后 ``source_oshash`` / ``source_size`` 恒非空, 不存在「双方都空即跳过」的分支.
    """

    __tablename__ = "organize_journal"  # type: ignore[assignment]
    __table_args__ = (UniqueConstraint("source_path", "target_path", name="uq_organize_journal_source_target"),)

    id: int | None = Field(default=None, primary_key=True)
    task_id: int | None = Field(default=None, index=True)
    """冗余记录入队任务, 便于按任务追查; 与协议正确性无关."""
    mode: str
    """MoveMode 的 value (move / copy / hardlink / symlink); 恢复靠它决定是否删源."""
    source_path: str
    """源的库内路径 (整理前, NFC)."""
    source_file_id: int | None = None
    source_oshash: str | None = None
    """覆写前源内容指纹; 协议保证写入前已补算为非空."""
    source_size: int | None = None
    source_metadata_id: int | None = None
    source_number: str | None = None
    target_path: str
    target_file_id: int | None = None
    """目标旧索引的 MediaFile.id; 目标未被索引时为 None, 不能作为恢复的前提."""
    backup_path: str
    phase: str = Field(default=OrganizeJournalPhase.PREPARED.value, index=True)
    last_error: str | None = None
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class _VrProperty(property):
    """``Metadata.vr`` 的实现, 只允许实例访问.

    类属性访问得到的是描述符本身, 与布尔值比较恒不相等: 该名字写进 SQL 表达式
    (例如 ``Metadata.vr == True``) 不报错, 会静默编译出 ``WHERE false`` 并返回空集.
    因此比较与真值判断直接报错, 该误用无法静默通过; SQL 判定一律用 ``metadata_vr_predicate()``.
    """

    __hash__ = property.__hash__

    def _reject(self) -> NoReturn:
        raise TypeError("Metadata.vr 只可用于实例; SQL 判定请用 metadata_vr_predicate()")

    def __eq__(self, other: object) -> bool:
        self._reject()

    def __ne__(self, other: object) -> bool:
        self._reject()

    def __bool__(self) -> bool:
        self._reject()


class Metadata(SQLModel, table=True):
    __tablename__ = "metadata"  # type: ignore[assignment]
    __table_args__ = (
        # number 唯一性大小写不敏感 (COLLATE NOCASE); 存库保留首次写入的原始大小写.
        Index("ix_metadata_number", text("number COLLATE NOCASE"), unique=True),
        # 列表默认排序 ORDER BY updated_at DESC, id ASC; 方向写进索引定义才不必临时排序:
        # 反向扫描升序索引得到的是 updated_at DESC, id DESC, 兜底列方向相反.
        Index("ix_metadata_updated_at_id", text("updated_at DESC"), "id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    number: str = Field(nullable=False)
    #: 番号类型; 只在条目创建时落定 (契约见 docs/dev/data-model.md), 不随挂载文件或后续刮削变化, 也不进对外 PATCH.
    content_type: ContentType = Field(default=ContentType.WESTERN, index=True)

    title: str | None = None
    actors: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    # studio/publisher/series 同时投影到目录表.
    studio: str | None = Field(default=None, index=True)
    publisher: str | None = Field(default=None, index=True)
    release: str | None = None
    runtime: int | None = None
    tags: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    series: str | None = Field(default=None, index=True)
    # 长文本存纯文本, 上游 HTML/实体在入库前经 utils.text 归一, 见 docs/dev/data-model.md.
    plot: str | None = None
    # 源站原文双轨 (通常日文): 与 title / plot 平行, 翻译只改写后者; original_plot 同口径归一.
    original_title: str | None = None
    original_plot: str | None = None
    directors: list[str] = Field(default_factory=list, sa_column=Column(JSON))

    poster_urls: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    thumb_urls: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    trailer_urls: list[str] = Field(default_factory=list, sa_column=Column(JSON))

    # 按站点分组, 禁止扁平合并.
    extrafanart_urls: dict[str, list[str]] = Field(default_factory=dict, sa_column=Column(JSON))
    # 幕后图: 按来源分组, 独立于 extrafanart_urls (规格 §3.5); 无论开关状态都持久化, 整理/物化期按开关消费.
    behind_scenes: dict[str, list[str]] = Field(
        default_factory=dict, sa_column=Column(JSON, server_default=text("'{}'"))
    )
    # 每站独立, 禁止折成单值.
    scores: dict[str, float] = Field(default_factory=dict, sa_column=Column(JSON))
    external_ids: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    source_urls: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    field_sources: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    # 逐字段语言声明: 键为字段名, 值为该字段取值语言; 只记录来源声明过的字段, 与 field_sources 平行.
    field_languages: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON, server_default=text("'{}'")))
    # 主来源详情页地址: 取标题胜出来源的 source_url, 标题来源无地址时留空; 聚合派生, 不接受 PATCH.
    website: str | None = None
    # 各站原始快照, 供离线重新聚合.
    raw: dict[str, dict[str, Any]] = Field(default_factory=dict, sa_column=Column(JSON))
    # 字段级锁定; 契约见 docs/dev/data-model.md.
    locked_fields: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False, server_default=text("'[]'"))
    )

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)

    @property
    def poster_url(self) -> str | None:
        return self.poster_urls[0] if self.poster_urls else None

    @property
    def thumb_url(self) -> str | None:
        return self.thumb_urls[0] if self.thumb_urls else None

    @property
    def trailer_url(self) -> str | None:
        return self.trailer_urls[0] if self.trailer_urls else None

    @property
    def extrafanart(self) -> list[str]:
        """最高优先级站点的剧照, 与 poster_url / thumb_url 取首项一致."""
        if not self.extrafanart_urls:
            return []
        return list(next(iter(self.extrafanart_urls.values())))

    @property
    def score(self) -> float | None:
        if not self.scores:
            return None
        return float(next(iter(self.scores.values())))

    @_VrProperty
    def vr(self) -> bool:
        """判定口径与词表见 `parsing.is_vr`; 不物化列, 因此重命名 / 合并标签的路径都不需要重算."""
        return is_vr(self.tags or [])


def metadata_vr_predicate() -> ColumnElement[bool]:
    """`Metadata.vr` 的 SQL 等价式: 标签整体命中 `parsing.VR_TAGS` (忽略大小写与首尾空白).

    谓词在查询时现算而不走物化列: ``tags`` 是真值列, 修改它的路径不止一处, 逐处重算必漏.
    """
    tags = func.json_each(col(Metadata.tags)).table_valued("value")
    return exists(select(1).select_from(tags).where(func.lower(func.trim(tags.c.value)).in_(VR_TAGS)))


def metadata_number_predicate(number: str) -> ColumnElement[bool]:
    """番号相等判定, 大小写不敏感.

    比较必须带 ``COLLATE NOCASE`` 才能命中 ``ix_metadata_number``; 等价式 ``lower(number) = lower(?)``
    无法命中该索引, 计划退化为覆盖索引扫描, 成本随表行数增长.
    """
    return col(Metadata.number).collate("NOCASE") == number


class Task(SQLModel, table=True):
    __tablename__ = "tasks"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    type: TaskType = Field(index=True)
    status: TaskStatus = Field(default=TaskStatus.QUEUED, index=True)
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON))
    result: dict | None = Field(default=None, sa_column=Column(JSON))
    error: str | None = None
    retries: int = Field(default=0)
    priority: int = Field(default=0)
    # 链根 id: 根任务指向自己, 裸任务为 None. 按此列一次取出整链.
    root_task_id: int | None = Field(default=None, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    started_at: datetime | None = None
    finished_at: datetime | None = None


class TaskLink(SQLModel, table=True):
    """后继边的 key 与去重以本表为准. 删除父任务只清理出边, 不删除子任务节点."""

    __tablename__ = "task_links"  # type: ignore[assignment]
    __table_args__ = (UniqueConstraint("parent_task_id", "key", name="uq_task_links_parent_key"),)

    id: int | None = Field(default=None, primary_key=True)
    parent_task_id: int = Field(foreign_key="tasks.id", index=True)
    child_task_id: int = Field(foreign_key="tasks.id", index=True)
    key: str = Field(nullable=False)
    """父内后继语义键; UNIQUE(parent, key) 保证同父同名一条边."""
    created_at: datetime = Field(default_factory=_utcnow)


class Library(SQLModel, table=True):
    """每个 MediaFile 必须持久关联到唯一 Library (library_id 非空 FK)."""

    __tablename__ = "libraries"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(nullable=False)
    path: str = Field(nullable=False)
    automation: LibraryAutomation = Field(default=LibraryAutomation.SCRAPE)
    """自动化级别: none 不监控 / watch 仅入库 / scrape 入库并自动刮削. 库本身始终有效."""
    auto_organize: bool = Field(default=False)
    """刮削成功后为该文件自动入队 ORGANIZE (单文件范围, 随刮削任务成链).

    与 `automation` 正交: none / watch 下手动刮削同样触发. 只影响新后继, 不撤销已入队的整理.
    """
    ingest: LibraryIngest = Field(default=LibraryIngest.NATIVE)
    """文件发现通道. clouddrive 不 schedule Observer, 由 webhook 按 cloud_path 分流."""
    cloud_path: str | None = None
    """CloudDrive 虚拟路径 (POSIX, 如 /115open/云下载). ingest=clouddrive 时必填."""
    recursive: bool = Field(default=True)
    patterns: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    move_mode: MoveMode = Field(default=MoveMode.MOVE)
    video_template: PathTemplate = Field(default=VIDEO_TEMPLATE_DEFAULT)
    link_template: PathTemplate | None = None
    """空则不创建链接. 非空时 ORGANIZE 在视频就位后按此模板写 strm 或符号链接, 必须在库外."""
    link_mode: LinkMode = Field(default=LinkMode.STRM)
    """link_template 非空时: strm 写 .strm 文本; symlink 做文件系统符号链接."""
    strm_content_template: StrmContentTemplate | None = None
    """仅 link_mode=strm: .strm 正文模板. 空则写视频绝对路径. 占位符与路径模板相同."""
    thumb_template: PathTemplate | None = None
    poster_template: PathTemplate | None = None
    fanart_template: PathTemplate | None = None
    extrafanart_template: PathTemplate | None = None
    extrafanart_name_template: ExtrafanartNameTemplate | None = None
    """剧照文件名模板; 空则 `{index}.jpg`. 只能是文件名, 必须含 `{index}` 或 `{index_padded}`."""
    nfo_template: PathTemplate | None = None
    trailer_template: PathTemplate | None = None
    subtitle_template: PathTemplate | None = None
    subtitle_extensions: SubtitleExtensions = Field(
        default_factory=lambda: list(DEFAULT_SUBTITLE_EXTENSIONS), sa_column=Column(JSON, nullable=False)
    )
    """ORGANIZE 时在视频同目录发现字幕的扩展名列表; 空列表关闭."""
    write_nfo: bool = Field(default=True)
    remote_throttle: RemoteThrottleMode = Field(default=RemoteThrottleMode.AUTO)
    """整理落盘到网盘挂载的节流模式 (media/mounts.py 令牌桶).

    auto 按目标路径挂载类型实时判定 (FUSE/NFS/CIFS 等远程挂载节流); on/off 手动钉死.
    远程挂载吃不住整理落盘的高频连续 IO, Errno 131 (FUSE 会话失效) 会令任务中断.
    """
    copy_resources: list[DownloadableResource] = Field(
        default_factory=lambda: [r for r in DownloadableResource if r != DownloadableResource.trailer],
        sa_column=Column(JSON, nullable=False),
    )
    template_overrides: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """显式设置的模板字段名名单 (值域见 TEMPLATE_OVERRIDE_FIELDS).

    名单内字段参与生效配置合成的库层 (None 也是显式值); 名单外视为继承全局. 该列只增不减:
    建库 / 改库请求中显式给出的模板字段名由 API 路由追加; 新建库为空, 全部模板字段跟随全局.
    """
    trailer_pattern: TrailerPattern = Field(default=DEFAULT_TRAILER_PATTERN, sa_column=Column(String, nullable=False))
    """匹配文件名 (含扩展名) 的正则; 命中则扫描/监控跳过. 空串关闭."""
    blacklist_patterns: list[BlacklistPattern] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """文件名正则列表, 命中任一则扫描/监控跳过, 并作为无效文件进入清理清单. 空列表关闭."""
    min_file_size: MinFileSize = Field(default=0)
    """最小视频大小 (字节). 小于此值的扫描视频在 REFRESH/监控跳过, 并作为无效文件进入清理清单. 0 关闭.

    只对扫描视频扩展名生效 (与 watcher.media_extensions / MEDIA_EXTENSIONS 同一套);
    图片、NFO、字幕、`.strm` 指针都不参与.
    """
    exclude_dirs: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """扫描时排除的目录 (库根下相对路径或绝对路径), 命中目录及其子树不入库、不触发监控、不参与失效判定.

    整理产物落在库内子目录时, 把该子目录配入此处. 与 `patterns` 的区别: patterns 是文件分类层的
    白名单, 本列在遍历入口剪枝, 且不参与 REFRESH 的失效判定.
    """


CONFIG_OVERRIDE_SCOPE_LIBRARY = "library"
"""config_overrides.scope_type 当前唯一取值; watch_dir 预留 (写入被拒), 见覆盖层规格 §3.1.1."""

# Library 行中与 naming section 同名的模板类字段 (规格 §3.1.3 字段分类表); template_overrides 名单的值域.
TEMPLATE_OVERRIDE_FIELDS = (
    "video_template",
    "link_template",
    "link_mode",
    "strm_content_template",
    "thumb_template",
    "poster_template",
    "fanart_template",
    "extrafanart_template",
    "extrafanart_name_template",
    "nfo_template",
    "trailer_template",
    "subtitle_template",
    "subtitle_extensions",
    "write_nfo",
    "copy_resources",
)


class ConfigOverride(SQLModel, table=True):
    """库级配置覆盖. payload 是稀疏 JSON: 键缺失 = 继承, 键存在 = 覆盖.

    禁止 JSON null (「继承」与「显式关闭」无法同时表达); 可空模板字段的「显式取空」写作空对象 {},
    由 `amane.config.overrides` 在解析期映射为 None. 校验契约与 section 白名单也在该模块.
    """

    __tablename__ = "config_overrides"  # type: ignore[assignment]
    __table_args__ = (UniqueConstraint("scope_type", "scope_id", "section", name="uq_config_overrides_scope_section"),)

    id: int | None = Field(default=None, primary_key=True)
    scope_type: str = Field(nullable=False)
    """作用域类型; 本阶段只写 library."""
    scope_id: int = Field(nullable=False)
    """作用域行 id; library 作用域时为 libraries.id."""
    section: str = Field(nullable=False)
    """配置节名; 只写已实现白名单 (common / naming / nfo), 预留节与 parser 一律拒绝."""
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    """稀疏覆盖; {} 哨兵表示对应模板字段显式取空, 不使用 null."""
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


PARSE_RULE_SCOPE_GLOBAL = "global"
"""parse_rules.scope_type: 全局作用域; scope_id 记 0 而不是 NULL, 见 ParseRule 注释."""

PARSE_RULE_SCOPE_LIBRARY = "library"
"""parse_rules.scope_type: 库级作用域, scope_id 记 libraries.id."""

RULE_CONTENT_TYPES: tuple[ContentType, ...] = (
    ContentType.CENSORED,
    ContentType.UNCENSORED,
    ContentType.AMATEUR,
    ContentType.CHINESE,
    ContentType.WESTERN,
)
"""识别词允许判定的类型值域 (规格 §3.1.6); fc2 / hentai 不在识别词值域."""


class ParseRule(SQLModel, table=True):
    """用户自定义识别词: 番号 / 路径关键词按 created_at 顺序覆盖类型判定.

    scope_id 用 0 表示全局而不是 NULL: SQLite 的 UNIQUE 认为 NULL 互不相等,
    用 NULL 会让「同一全局规则重复插入」不被 UNIQUE 拦截.
    """

    __tablename__ = "parse_rules"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("scope_type", "scope_id", "kind", "content_type", "pattern", name="uq_parse_rules_scope_rule"),
    )

    id: int | None = Field(default=None, primary_key=True)
    scope_type: str = Field(nullable=False)
    """global (scope_id=0) | library (scope_id=libraries.id)."""
    scope_id: int = Field(nullable=False)
    kind: RuleKind = Field(nullable=False)
    """番号关键词 (匹配识别出的番号) 或路径关键词 (匹配完整路径), 见 parsing.rules.RuleKind."""
    content_type: ContentType = Field(nullable=False)
    """命中后判定的类型; 写入值域限 RULE_CONTENT_TYPES."""
    pattern: str = Field(nullable=False)
    """字面关键词 (大小写不敏感) 或 r: 前缀的正则; 保存与 ParseRuleSet 构造都经 RE2 编译校验."""
    enabled: bool = Field(default=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Schedule(SQLModel, table=True):
    __tablename__ = "schedules"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str | None = None
    cron: str = Field(nullable=False)
    task_type: RoutineType = Field()
    payload: dict = Field(default_factory=dict, sa_column=Column(JSON))
    enabled: bool = Field(default=True)
    last_run: datetime | None = None
    next_run: datetime | None = None


class ScanJob(SQLModel, table=True):
    """保存的扫描作业: 一组来源路径 + 一套扫描参数, 可反复复跑.

    复跑为每个 path 提交一个 REFRESH (payload 带 `scan_job_id`), 作业本身不是任务类型.
    排除目录取库级 `Library.exclude_dirs`, 不在作业上覆盖 —— 它描述库的物理布局, 与扫描参数无关.
    """

    __tablename__ = "scan_jobs"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(nullable=False)
    library_id: int = Field(foreign_key="libraries.id", index=True)
    """所属库. 扫描范围与过滤规则都取自该库."""

    paths: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """扫描范围目录列表 (库内子目录的绝对路径); 空 = 整库."""

    recursive: bool | None = None
    """覆盖库的 recursive; None = 沿用库设置."""

    patterns: list[str] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    """覆盖库的 patterns; None = 沿用库设置."""

    scrape_pending: bool = Field(default=True)
    """复跑时是否刮削「待处理」的文件."""

    use_cache: list[str] = Field(default_factory=lambda: ["metadata", "trans"], sa_column=Column(JSON, nullable=False))
    """刮削缓存种类; 缺省与 REFRESH 的默认一致."""

    last_run_task_id: int | None = Field(default=None, index=True)
    """最近一次复跑产生的 REFRESH 根任务 id."""

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime | None = None


class Feed(SQLModel, table=True):
    """远程发现源. 间隔与刮削属性按源绑定, 不写入 HotSettings."""

    __tablename__ = "feeds"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(nullable=False)
    url: str = Field(unique=True, nullable=False, index=True)
    group: str = Field(default="", nullable=False)
    """斜杠伪路径 (如 jav/rsshub). 空串为未分组; 前端据此建树, 库内不存目录实体."""
    enabled: bool = Field(default=True)
    """是否纳入定期拉取. 关闭后仍可立即拉取."""
    auto_enqueue: bool = Field(default=True)
    """发现新番号时是否入队 SCRAPE. 关闭后仍写 FeedItem, 刮削改由历史表手动选."""
    interval_seconds: int = Field(default=3600)
    """拉取间隔 (秒). 范围由 API 校验 60–86400; 表单默认按小时."""
    number_pattern: str | None = None
    """可选正则; 设置后只使用该正则, 不回退 extract_number."""
    content_type: ContentType | None = None
    """显式内容类型; None 则 infer_content_type."""
    use_cache: list[str] = Field(default_factory=lambda: ["metadata", "trans"], sa_column=Column(JSON, nullable=False))
    ignore_keywords: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """字面量关键词; 标题或番号命中则写入 ignored_at, 不入队 SCRAPE."""
    etag: str | None = None
    last_modified: str | None = None
    next_fetch_at: datetime | None = None
    last_fetched_at: datetime | None = None
    last_error: str | None = None
    last_enqueued: int = Field(default=0)


class FeedItem(SQLModel, table=True):
    """某源曾见过的 RSS/Atom 条目. (feed_id, item_key) 是去重真值."""

    __tablename__ = "feed_items"  # type: ignore[assignment]
    # 列表 ORDER BY coalesce(published_at, created_at), id; 表达式必须与查询一致才能命中该索引.
    __table_args__ = (
        UniqueConstraint("feed_id", "item_key", name="uq_feed_items_feed_id_item_key"),
        Index("ix_feed_items_list_order", text("coalesce(published_at, created_at)"), "id"),
        # 默认视图同时带 ignored_at IS NULL, 过滤列进前缀才能一并满足筛选与排序;
        # state=all 不带该过滤, 仍走 ix_feed_items_list_order.
        Index("ix_feed_items_state_list_order", "ignored_at", text("coalesce(published_at, created_at)"), "id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    feed_id: int = Field(foreign_key="feeds.id", index=True)
    item_key: str = Field(nullable=False)
    title: str | None = None
    link: str | None = None
    description: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    """条目正文 (RSS description / Atom content), 供阅读器渲染. 首次写入后不随源更新."""
    number: str | None = None
    ignored_at: datetime | None = Field(default=None, index=True)
    read_at: datetime | None = Field(default=None, index=True)
    """用户已读时间. 与 ignored_at 正交, 不改变去重, 不随源更新."""
    published_at: datetime | None = None
    """源给出的发布时间 (RSS pubDate / Atom published, 否则 updated). 列表按此新→旧; 空则回退 created_at."""
    created_at: datetime = Field(default_factory=_utcnow)


class Resource(SQLModel, table=True):
    """一等存储 (非 LRU). url 为 locator: 外部图用真实 URL; 裁剪派生用
    ``derived:{sha256(src_url)}:crop:{args}`` (args 为右侧比或 ``box:L,T,R,B``).
    """

    __tablename__ = "resources"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    url: str = Field(unique=True, nullable=False, index=True)
    file_path: str = Field(nullable=False, index=True)
    """相对 resources 目录的两级散列路径; 按 hash 前缀定位时依赖其索引."""
    content_hash: str | None = None
    """文件 SHA-256; 就地超分后必须更新."""
    size: int | None = None
    mime_type: str | None = None
    """入库与就地超分后按内容判定; ``NULL`` 与 ``application/octet-stream`` 表示类型未定."""
    meta: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSON))
    """派生/处理追溯. 裁剪: {'op':'crop','src':源url,'args':str};
    任意资源被超分后追加 {'sr': {tool,model,scale}}. 判裁切按 ``scale`` 从盘上尺寸除回. 原始未处理图为 {}."""
    downloaded_at: datetime = Field(default_factory=_utcnow)


# --- 分类索引 (爬取侧投影) ---
#
# Metadata 上 JSON/标量列仍是刮削与 NFO 真值; 下列实体 + 关联表是查询投影.
# Actor 为一等人物实体 (孤儿保留): name 为展示名, 别名行在 ActorAlias; 跨名屏蔽见 FacetRule(block).


class Actor(SQLModel, table=True):
    """人物元数据宿主; 无影片关联时保留. name 为展示名 (全局唯一); 别名见 ActorAlias."""

    __tablename__ = "actors"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)

    gender: ActorGender = Field(default=ActorGender.UNKNOWN, index=True)
    birthday: str | None = None
    birthplace: str | None = None
    height: int | None = None
    bust: int | None = None
    waist: int | None = None
    hip: int | None = None
    cup: str | None = None
    overview: str | None = None
    tagline: str | None = None
    image_urls: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    provider_ids: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    source_urls: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    field_sources: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))
    raw: dict[str, dict[str, Any]] = Field(default_factory=dict, sa_column=Column(JSON))
    # 人物字段级锁定; 契约见 docs/dev/data-model.md.
    locked_fields: list[str] = Field(
        default_factory=list, sa_column=Column(JSON, nullable=False, server_default=text("'[]'"))
    )

    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class ActorAlias(SQLModel, table=True):
    """ID→名称一对多. ``(actor_id, name)`` 唯一; ``name`` 列不设全局唯一.
    不存展示名; 切换展示名须同时交换行 (旧展示名入表, 新展示名出表).
    """

    __tablename__ = "actor_aliases"  # type: ignore[assignment]
    __table_args__ = (UniqueConstraint("actor_id", "name", name="uq_actor_aliases_actor_name"),)

    id: int | None = Field(default=None, primary_key=True)
    actor_id: int = Field(foreign_key="actors.id", ondelete="CASCADE", nullable=False, index=True)
    name: str = Field(nullable=False, index=True)
    position: int = Field(default=0)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class ActorMappingSource(SQLModel, table=True):
    """演员名映射数据源的同步状态; 数据本体不落库, 落地态是 Actor/ActorAlias."""

    __tablename__ = "actor_mapping_sources"  # type: ignore[assignment]

    name: str = Field(primary_key=True)
    """源标识 (jam / mdc), 同时是启用开关的载体."""
    url: str = Field(nullable=False)
    """raw 映射文件的拉取地址."""
    enabled: bool = Field(default=False, nullable=False)
    last_synced_at: datetime | None = None
    content_hash: str | None = None
    """上次同步内容的 hash; 相同则跳过调和."""
    entries: int = Field(default=0, nullable=False)
    notices: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    """上次同步的 notice 清单 (冲突跳过等), 任务结果之外的第二份留痕."""


class Director(SQLModel, table=True):
    """无影片关联时不自动删除."""

    __tablename__ = "directors"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)
    is_favorite: bool = Field(default=False, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Tag(SQLModel, table=True):
    """爬取侧标签; 与 UserTag 隔离."""

    __tablename__ = "tags"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)
    # 用户手工状态, 与刮削投影正交: 投影重建只按 name get-or-create.
    is_favorite: bool = Field(default=False, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Studio(SQLModel, table=True):
    __tablename__ = "studios"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)
    is_favorite: bool = Field(default=False, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Publisher(SQLModel, table=True):
    __tablename__ = "publishers"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)
    is_favorite: bool = Field(default=False, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class Series(SQLModel, table=True):
    __tablename__ = "series"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)
    is_favorite: bool = Field(default=False, nullable=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


#: 可收藏的分类种类 → 实体模型. 新增可收藏的分类时在此登记, 并在该实体表加 ``is_favorite`` 列;
#: 路由的 400 判定与 repo 的列表达式一律从这里派生, 不另写 kind 名单.
FAVORITE_FACET_ENTITIES: dict[FacetKind, type[Director] | type[Tag] | type[Studio] | type[Publisher] | type[Series]] = {
    FacetKind.DIRECTOR: Director,
    FacetKind.TAG: Tag,
    FacetKind.STUDIO: Studio,
    FacetKind.PUBLISHER: Publisher,
    FacetKind.SERIES: Series,
}

FAVORITE_FACET_KINDS: frozenset[FacetKind] = frozenset(FAVORITE_FACET_ENTITIES)


class FacetRule(SQLModel, table=True):
    """爬取侧分类规则: 单跳 alias 或 block; 按 (kind, source_name) 唯一."""

    __tablename__ = "facet_rules"  # type: ignore[assignment]
    __table_args__ = (UniqueConstraint("kind", "source_name", name="uq_facet_rules_kind_source"),)

    id: int | None = Field(default=None, primary_key=True)
    kind: FacetKind = Field(index=True)
    source_name: str = Field(nullable=False, index=True)
    action: FacetRuleAction = Field()
    target_name: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class MetadataActor(SQLModel, table=True):
    __tablename__ = "metadata_actors"  # type: ignore[assignment]
    # 主键 (metadata_id, X) 只能从条目侧定位; 反向索引供按 X 筛选、计数与删 X 时的外键检查.
    __table_args__ = (Index("ix_metadata_actors_actor_id", "actor_id", "metadata_id"),)

    metadata_id: int = Field(foreign_key="metadata.id", primary_key=True, ondelete="CASCADE")
    actor_id: int = Field(foreign_key="actors.id", primary_key=True)
    position: int = Field(default=0)


class MetadataDirector(SQLModel, table=True):
    __tablename__ = "metadata_directors"  # type: ignore[assignment]
    __table_args__ = (Index("ix_metadata_directors_director_id", "director_id", "metadata_id"),)

    metadata_id: int = Field(foreign_key="metadata.id", primary_key=True, ondelete="CASCADE")
    director_id: int = Field(foreign_key="directors.id", primary_key=True)
    position: int = Field(default=0)


class MetadataTag(SQLModel, table=True):
    __tablename__ = "metadata_tags"  # type: ignore[assignment]
    __table_args__ = (Index("ix_metadata_tags_tag_id", "tag_id", "metadata_id"),)

    metadata_id: int = Field(foreign_key="metadata.id", primary_key=True, ondelete="CASCADE")
    tag_id: int = Field(foreign_key="tags.id", primary_key=True)
    position: int = Field(default=0)


# --- 用户注解 (与爬取数据隔离) ---


class UserTag(SQLModel, table=True):
    """用户标签; 刮削路径永不触碰."""

    __tablename__ = "user_tags"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(unique=True, nullable=False, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class MetadataUserTag(SQLModel, table=True):
    __tablename__ = "metadata_user_tags"  # type: ignore[assignment]
    __table_args__ = (Index("ix_metadata_user_tags_user_tag_id", "user_tag_id", "metadata_id"),)

    metadata_id: int = Field(foreign_key="metadata.id", primary_key=True, ondelete="CASCADE")
    user_tag_id: int = Field(foreign_key="user_tags.id", primary_key=True, ondelete="CASCADE")


class ActorUserTag(SQLModel, table=True):
    """演员与用户标签的挂载关系; 与 ``MetadataUserTag`` 同形, 不保序."""

    __tablename__ = "actor_user_tags"  # type: ignore[assignment]
    __table_args__ = (Index("ix_actor_user_tags_user_tag_id", "user_tag_id", "actor_id"),)

    actor_id: int = Field(foreign_key="actors.id", primary_key=True, ondelete="CASCADE")
    user_tag_id: int = Field(foreign_key="user_tags.id", primary_key=True, ondelete="CASCADE")


class Comment(SQLModel, table=True):
    """``updated_at`` 晚于 ``created_at`` 表示正文被编辑过; 未编辑时两列相等."""

    __tablename__ = "comments"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    metadata_id: int = Field(foreign_key="metadata.id", index=True, ondelete="CASCADE")
    body: str = Field(nullable=False)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class AgentSessionStatus(StrEnum):
    ACTIVE = "active"
    AWAITING_APPROVAL = "awaiting_approval"
    CLOSED = "closed"


class SavedQueryEntity(StrEnum):
    """交付目标, 决定 Browse 深链与主键语义."""

    METADATA = "metadata"
    ACTOR = "actor"
    DATA = "data"


DEFAULT_SESSION_TITLE = "新会话"
"""会话标题默认值; 建表、创建请求与标题生成失败的回退共用."""


class AgentSession(SQLModel, table=True):
    """会话索引; 完整 trace 落盘, 不在本表."""

    __tablename__ = "agent_sessions"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(default=DEFAULT_SESSION_TITLE, nullable=False)
    status: AgentSessionStatus = Field(default=AgentSessionStatus.ACTIVE, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)


class SavedQuery(SQLModel, table=True):
    """查询预设; 权威为 SQL, 结果仅内存缓存."""

    __tablename__ = "saved_queries"  # type: ignore[assignment]

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(nullable=False)
    description: str = Field(default="", nullable=False)
    sql: str = Field(nullable=False)
    entity: SavedQueryEntity = Field(index=True)
    session_id: int | None = Field(default=None, foreign_key="agent_sessions.id", index=True)
    persisted: bool = Field(default=False, index=True)
    created_at: datetime = Field(default_factory=_utcnow)
    updated_at: datetime = Field(default_factory=_utcnow)
