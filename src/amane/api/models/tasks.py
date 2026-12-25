from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from fastapi import HTTPException
from pydantic import BaseModel, Field, TypeAdapter, field_validator, model_validator

from ...db import MediaFile, Repository, TaskStatus, TaskType
from ...db.embeddings import EmbeddingKind
from ...handlers import (
    ActorMappingSyncPayload,
    ActorMappingSyncResult,
    ActorPushPayload,
    ActorPushResult,
    ActorScrapeResult,
    CacheKind,
    CleanupPayload,
    CleanupResult,
    DeletePayload,
    DeleteResult,
    OrganizePayload,
    OrganizeResult,
    R18ImportPayload,
    R18ImportResult,
    RefreshPayload,
    RefreshResult,
    RescrapePayload,
    RescrapeResult,
    ScanInvalidPayload,
    ScanInvalidResult,
    ScrapePayload,
    ScrapeResult,
    SemanticBenchmarkResult,
    SemanticIndexResult,
    SubtitleFetchResult,
    UpscalePayload,
    UpscaleResult,
)
from ...organize.verify import VerifyIssue
from ...parsing import ContentType, ParseRuleSet, infer_content_type, parse_file_info

RulesFor = Callable[[int], Awaitable[ParseRuleSet]]
"""按库取识别词集的提供者 (``AppRuntime.parse_rules_for``); 任务请求解析注入用."""


class TaskChildStatusCounts(BaseModel):
    """直接后继按状态计数. 四字段之和等于 child_count."""

    queued: int = 0
    running: int = 0
    done: int = 0
    failed: int = 0


TaskResultPayload = Annotated[
    RefreshResult
    | OrganizeResult
    | ScanInvalidResult
    | DeleteResult
    | ScrapeResult
    | CleanupResult
    | ActorMappingSyncResult
    | UpscaleResult
    | R18ImportResult
    | ActorScrapeResult
    | ActorPushResult
    | RescrapeResult
    | SemanticIndexResult
    | SemanticBenchmarkResult
    | SubtitleFetchResult,
    Field(discriminator="type"),
]
"""任务结果按任务类型判别; 各成员自带 `type` 字面量, 前端据此收窄."""

_RESULT_ADAPTER: TypeAdapter[TaskResultPayload] = TypeAdapter(TaskResultPayload)


class TaskListItem(BaseModel):
    """列表与树: 不含 payload 与 result 等重字段, 展开时再取详情."""

    id: int
    type: TaskType
    status: TaskStatus
    title: str | None = None
    """scrape→番号, actor_scrape→演员名, refresh/organize/trash→库名."""
    error: str | None = None
    retries: int = 0
    priority: int = 0
    root_task_id: int | None = None
    """根任务指向自己; 裸任务为 None. 前端据此判断是否顶级节点."""
    child_count: int = 0
    """TaskLink 出边数. 树节点是否可展开看这个."""
    child_status: TaskChildStatusCounts = Field(default_factory=TaskChildStatusCounts)
    """折叠节点据此标失败/运行数, 不必展开整层."""
    created_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class TaskChildItem(TaskListItem):
    link_key: str
    """父节点内后继语义键 (如 scrape:{media_file_id})."""


class TaskResponse(TaskListItem):
    """详情: 额外带 payload 与按类型的 result."""

    payload: dict = Field(default_factory=dict)
    result: TaskResultPayload | None = None

    @field_validator("result", mode="before")
    @classmethod
    def _validated_result(cls, value: object) -> object:
        """结果按判别联合校验; 旧行与坏数据读不出来时置空, 不做迁移."""
        if value is None or isinstance(value, BaseModel):
            return value
        try:
            return _RESULT_ADAPTER.validate_python(value)
        except ValueError:
            return None


class TaskListResponse(BaseModel):
    items: list[TaskListItem]
    total: int


class TaskChildListResponse(BaseModel):
    items: list[TaskChildItem]
    total: int
    """不受本页 limit/offset 截断."""


class TaskBatchAction(StrEnum):
    CANCEL = "cancel"
    DELETE = "delete"
    RETRY = "retry"


class TaskBatchRequest(BaseModel):
    action: TaskBatchAction
    task_ids: list[int] | None = Field(default=None, min_length=1, max_length=1000)
    """按 ID 操作; 与 status/type 互斥."""
    status: list[TaskStatus] | None = Field(default=None, min_length=1)
    """与列表查询同形; 未传则不限. 与 task_ids 互斥."""
    type: list[TaskType] | None = Field(default=None, min_length=1)
    """与列表查询同形; 未传则不限. 与 task_ids 互斥."""

    @model_validator(mode="after")
    def _exclusive_scope(self) -> Self:
        if self.task_ids is not None and (self.status is not None or self.type is not None):
            raise ValueError("task_ids 与 status/type 不能同时指定")
        return self


class TaskBatchResponse(BaseModel):
    affected: int = 0
    skipped: int = 0
    missing: int = 0
    submitted: int = 0
    task_ids: list[int] = Field(default_factory=list)
    """retry 新建任务的 id; 其它 action 为空."""


class TaskWorkerResponse(BaseModel):
    paused: bool


class ScrapeRequest(BaseModel):
    number: str | None = Field(default=None)
    media_id: int | None = Field(default=None, description="MediaFile ID. 通常仅用于内部提交任务，手动提交无需指定")
    content_type: ContentType | None = Field(
        default=None, description="内容类型; 未给出时: 仅 media_id 按文件路径推断, 有 number 时按番号推断"
    )
    use_cache: set[CacheKind] = Field(
        default_factory=lambda: {CacheKind.metadata, CacheKind.trans},
        description="启用的缓存种类 (metadata: 复用 DB per-site 快照; trans: 复用译文). 空集 = 全部强制刷新",
    )

    @field_validator("number", mode="before")
    @classmethod
    def _normalize_number(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def _check_source(self) -> Self:
        if self.number is None and self.media_id is None:
            raise ValueError("Either 'number' or 'media_id' must be provided")
        return self

    async def resolve(self, repo: Repository, *, rules_for: RulesFor | None = None) -> ScrapePayload:
        """media 不存在时抛 HTTPException(404).

        ``rules_for`` 非空时按 media 所属库取识别词集, 注入番号预解析 (该库 ParseRuleSet).
        """
        media = await repo.get_media_file(self.media_id) if self.media_id is not None else None
        rules = await rules_for(media.library_id) if rules_for is not None and media is not None else None
        payload = self.build_payload(media, rules=rules)
        if payload is None:
            raise HTTPException(status_code=404, detail=f"媒体文件 {self.media_id} 不存在")
        return payload

    def build_payload(self, media: MediaFile | None, rules: ParseRuleSet | None = None) -> ScrapePayload | None:
        """``media_id`` 非空时用调用方查到的行组装; 该行为 None 时返回 None, 由调用方决定计入 missing 还是 404."""
        if self.media_id is not None:
            if media is None:
                return None
            if self.number is not None:
                return ScrapePayload(
                    number=self.number,
                    content_type=self.content_type or parse_file_info(text=self.number, rules=rules).content_type,
                    media_file_id=self.media_id,
                    use_cache=self.use_cache,
                )
            parsed = parse_file_info(media.path, rules=rules)
            assert parsed.number is not None
            return ScrapePayload(
                number=parsed.number,
                content_type=self.content_type or parsed.content_type,
                media_file_id=self.media_id,
                use_cache=self.use_cache,
            )
        assert self.number is not None
        return ScrapePayload(
            number=self.number,
            content_type=self.content_type or infer_content_type(self.number),
            use_cache=self.use_cache,
        )


class RefreshSubmission(RefreshPayload):
    type: Literal["refresh"]


class OrganizeSubmission(OrganizePayload):
    type: Literal["organize"]

    async def resolve(self, repo: Repository) -> None:
        """在库值回填之前记录用户显式给出的字段: 两者都落库的库值不得冒充用户显式值压掉覆盖表."""
        self.explicit_fields = [
            name
            for name in ("write_nfo", "copy_resources")
            if name in self.model_fields_set and getattr(self, name) is not None
        ]
        await super().resolve(repo)


class ScanInvalidSubmission(ScanInvalidPayload):
    type: Literal["scan_invalid"]


class DeleteSubmission(DeletePayload):
    type: Literal["delete"]


class ScrapeSubmission(ScrapeRequest):
    type: Literal["scrape"]


class ActorMappingSyncSubmission(ActorMappingSyncPayload):
    """POST /api/tasks body 的演员名映射同步形态."""


class CleanupSubmission(CleanupPayload):
    type: Literal["cleanup"]


class UpscaleSubmission(UpscalePayload):
    type: Literal["upscale"]


class R18ImportSubmission(R18ImportPayload):
    type: Literal["r18_import"]


class RescrapeSubmission(RescrapePayload):
    type: Literal["rescrape"]


class SemanticIndexSubmission(BaseModel):
    type: Literal["semantic_index"]
    limit: int | None = Field(default=None, ge=1, description="单次最多处理的条目数; 空表示全库")
    force: bool = Field(default=False, description="忽略未变化的跳过判据, 全部重算")
    kinds: list[EmbeddingKind] = Field(
        default_factory=lambda: list(EmbeddingKind),
        min_length=1,
    )


class SemanticBenchmarkSubmission(BaseModel):
    type: Literal["semantic_benchmark"]


class ActorScrapeSubmission(BaseModel):
    type: Literal["actor_scrape"]
    actor_id: int = Field(description="Actor 实体 ID")
    use_cache: set[CacheKind] = Field(
        default_factory=lambda: {CacheKind.metadata, CacheKind.trans},
        description="启用的缓存种类 (metadata: 复用 Actor.raw; trans: 预留译文). 空集 = 全部强制刷新",
    )


class ActorPushSubmission(ActorPushPayload):
    type: Literal["actor_push"]


TaskSubmission = Annotated[
    RefreshSubmission
    | OrganizeSubmission
    | ScanInvalidSubmission
    | DeleteSubmission
    | ScrapeSubmission
    | CleanupSubmission
    | UpscaleSubmission
    | R18ImportSubmission
    | ActorScrapeSubmission
    | ActorPushSubmission
    | RescrapeSubmission
    | SemanticIndexSubmission
    | SemanticBenchmarkSubmission
    | ActorMappingSyncSubmission,
    Field(discriminator="type"),
]


RoutineSubmission = Annotated[
    CleanupSubmission
    | UpscaleSubmission
    | R18ImportSubmission
    | RescrapeSubmission
    | SemanticIndexSubmission
    | ActorMappingSyncSubmission,
    Field(discriminator="type"),
]


class TaskBatchSubmitRequest(BaseModel):
    """逐项与 ``POST /tasks`` 的 body 同形, 只是包成数组."""

    submissions: list[TaskSubmission] = Field(min_length=1, max_length=1000)
    """上限是单次请求的任务条数, 与既有批量端点的 id 列表同口径."""


class TaskBatchSubmitResponse(BaseModel):
    submitted: int
    """实际入队的条数; ACTOR_SCRAPE 复用既有 queued/running 任务时也计入."""
    missing: int
    """目标实体不存在的条数 (404). 三个计数之和等于请求的条数."""
    skipped: int
    """与同请求内前面某条语义重复 (同番号同文件 / 同演员) 而丢弃的条数."""
    task_ids: list[int]
    """与请求同序, 已去掉被丢弃的条目."""


class TaskVerifyResponse(BaseModel):
    """GET /api/tasks/{id}/verify: 整理任务产物的定向巡检报告 (只读)."""

    issues: list[VerifyIssue]
    scanned_dirs: int


class SubtitleCompareCue(BaseModel):
    """单条字幕的原文/译文对照."""

    index: str
    timecode: str
    orig: str
    translated: str


class SubtitleCompareResponse(BaseModel):
    """GET /api/tasks/{id}/subtitle-compare: 翻译任务逐 cue 比对数据."""

    task_id: int
    metadata_id: int
    source: str | None = None
    orig_language: str | None = None
    translated_language: str | None = None
    translated: bool = False
    translated_path: str | None = None
    orig_source: Literal["snapshot", "ref_download", "missing"]
    cues: list[SubtitleCompareCue] = Field(default_factory=list)
