import asyncio
import hashlib
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, TypeAdapter, ValidationError

from ...app.runtime import AppRuntime
from ...config import ConfigManager, ConfigResolver, NamingConfig
from ...crawlers.subtitle import (
    SubtitleCandidate,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSourceError,
)
from ...crawlers.subtitle.srt import SrtCue, parse_srt
from ...crawlers.subtitle.validator import SubtitleValidationError, validate_subtitle_bytes
from ...db import Library, MediaFile, Repository
from ...db.models import SortOrder, Task, TaskSortField, TaskStatus, TaskType
from ...handlers import ActorScrapePayload, ScrapePayload
from ...handlers.models import OrganizeResult, SubtitleFetchPayload, SubtitleFetchResult, SubtitleFileOutcome
from ...handlers.subtitle_fetch import build_subtitle_sources, resolve_subtitle_target, retry_subtitle_transport
from ...net import RequestError
from ...observability import TaskLogPage, build_record_zip, read_task_log, task_dir_for
from ...organize import discover_subtitles
from ...organize.verify import verify_task_dirs
from ...parsing import parse_file_info
from ...utils.model import to_resp
from ..deps import ConfigDep, RepoDep, RuntimeDep
from ..models import (
    ActorScrapeSubmission,
    ScrapeSubmission,
    SubtitleCompareCue,
    SubtitleCompareResponse,
    TaskBatchSubmitRequest,
    TaskBatchSubmitResponse,
    TaskChildItem,
    TaskChildListResponse,
    TaskChildStatusCounts,
    TaskListItem,
    TaskListResponse,
    TaskResponse,
    TaskSubmission,
    TaskVerifyResponse,
)
from ..models.tasks import TaskBatchRequest, TaskBatchResponse, TaskWorkerResponse
from ..support.task_batch import execute_task_batch
from ..support.task_resolve import resolve_submission

logger = structlog.get_logger()

router = APIRouter(prefix="/tasks", tags=["tasks"])

# 标题取库名的任务类型: payload 带 `library_id` 的库内任务.
_LIBRARY_TASK_TYPES = (TaskType.REFRESH, TaskType.ORGANIZE, TaskType.SCAN_INVALID, TaskType.DELETE)


async def _task_titles(repo: RepoDep, tasks: Sequence[Task]) -> dict[int, str | None]:
    """scrape→番号, actor_scrape→演员名, subtitle_fetch→条目番号, 库内任务→库名. 批量查库, 避免列表 N+1."""
    actor_ids = {
        int(p["actor_id"])
        for t in tasks
        if t.type == TaskType.ACTOR_SCRAPE and isinstance((p := t.payload or {}).get("actor_id"), int)
    }
    library_ids = {
        int(p["library_id"])
        for t in tasks
        if t.type in _LIBRARY_TASK_TYPES and isinstance((p := t.payload or {}).get("library_id"), int)
    }
    subtitle_ids = {
        int(p["metadata_id"])
        for t in tasks
        if t.type == TaskType.SUBTITLE_FETCH
        and isinstance((p := t.payload or {}).get("metadata_id"), int)
        and not isinstance(p["metadata_id"], bool)
    }
    actor_names = await repo.get_actor_names(list(actor_ids))
    library_names = await repo.get_library_names(list(library_ids))
    subtitle_numbers = {
        meta.id: meta.number for meta in await repo.get_metadata_by_ids(sorted(subtitle_ids)) if meta.id is not None
    }
    out: dict[int, str | None] = {}
    for t in tasks:
        if t.id is None:
            continue
        payload = t.payload or {}
        title: str | None = None
        if t.type == TaskType.SCRAPE:
            number = payload.get("number")
            title = str(number) if number else None
        elif t.type == TaskType.ACTOR_SCRAPE:
            actor_id = payload.get("actor_id")
            title = actor_names.get(int(actor_id)) if isinstance(actor_id, int) else None
        elif t.type == TaskType.SUBTITLE_FETCH:
            metadata_id = payload.get("metadata_id")
            title = (
                subtitle_numbers.get(metadata_id)
                if isinstance(metadata_id, int) and not isinstance(metadata_id, bool)
                else None
            )
        elif t.type in _LIBRARY_TASK_TYPES:
            library_id = payload.get("library_id")
            title = library_names.get(int(library_id)) if isinstance(library_id, int) else None
        out[t.id] = title
    return out


def _child_status(counts: dict[TaskStatus, int] | None) -> TaskChildStatusCounts:
    counts = counts or {}
    return TaskChildStatusCounts(
        queued=counts.get(TaskStatus.QUEUED, 0),
        running=counts.get(TaskStatus.RUNNING, 0),
        done=counts.get(TaskStatus.DONE, 0),
        failed=counts.get(TaskStatus.FAILED, 0),
    )


async def _decorate_tasks[T: TaskListItem](repo: RepoDep, tasks: Sequence[Task], model: type[T]) -> list[T]:
    """展示标题 + 直接后继计数. 一次批量, 避免列表 N+1.

    传 `TaskListItem` 得列表用的精简形状; 传 `TaskResponse` 时结果按判别联合校验.
    """
    titles = await _task_titles(repo, tasks)
    status_map = await repo.child_status_counts([t.id for t in tasks if t.id is not None])
    items: list[T] = []
    for t in tasks:
        child_status = _child_status(status_map.get(t.id) if t.id is not None else None)
        items.append(
            to_resp(model, t).model_copy(
                update={
                    "title": titles.get(t.id) if t.id is not None else None,
                    "child_count": child_status.queued + child_status.running + child_status.done + child_status.failed,
                    "child_status": child_status,
                }
            )
        )
    return items


async def _to_resp(repo: RepoDep, task: Task) -> TaskResponse:
    """详情: 结果按判别联合校验, 并核对成员类型与任务类型; 读不出来或不一致时置空."""
    resp = (await _decorate_tasks(repo, [task], TaskResponse))[0]
    if task.result is None:
        return resp
    # 缺 type 的行属预期状态 (每次展开都会命中), 降到 debug; 真的写坏了要靠记录目录排查.
    if resp.result is None:
        logger.debug("task result unreadable", task_id=task.id, task_type=str(task.type))
        return resp
    if resp.result.type != task.type:
        logger.debug(
            "task result type mismatch",
            task_id=task.id,
            task_type=str(task.type),
            result_type=str(resp.result.type),
        )
        return resp.model_copy(update={"result": None})
    return resp


@router.get("")
async def list_tasks(
    repo: RepoDep,
    status: Annotated[list[TaskStatus] | None, Query(description="Filter by task status (multiple)")] = None,
    type: Annotated[list[TaskType] | None, Query(description="Filter by task type (multiple)")] = None,
    root_task_id: Annotated[
        int | None, Query(description="Filter to a task chain (all tasks sharing the root)")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    sort_by: Annotated[TaskSortField, Query(description="Sort field")] = TaskSortField.CREATED_AT,
    order: Annotated[SortOrder, Query(description="Sort order")] = SortOrder.DESC,
) -> TaskListResponse:
    """默认只返回链根 (roots_only). 子任务由 /children 按需加载;
    显式 root_task_id 时返回该链全部任务."""
    items = (
        await repo.list_tasks_by_root(root_task_id)
        if root_task_id is not None
        else await repo.list_tasks(
            statuses=status, task_types=type, limit=limit, offset=offset, sort_by=sort_by, order=order, roots_only=True
        )
    )
    total = (
        len(items)
        if root_task_id is not None
        else await repo.count_tasks(statuses=status, task_types=type, roots_only=True)
    )
    return TaskListResponse(items=await _decorate_tasks(repo, items, TaskListItem), total=total)


@router.get("/{task_id}/children")
async def get_task_children(
    task_id: int,
    repo: RepoDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TaskChildListResponse:
    """直接后继 (TaskLink 出边). total 为出边总数, 不受本页截断."""
    if await repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    pairs = await repo.list_children(task_id, limit=limit, offset=offset)
    decorated = await _decorate_tasks(repo, [task for task, _ in pairs], TaskListItem)
    parent_counts = await repo.child_status_counts([task_id])
    total = sum(parent_counts.get(task_id, {}).values())
    return TaskChildListResponse(
        items=[
            TaskChildItem.model_validate({**resp.model_dump(), "link_key": key})
            for resp, (_, key) in zip(decorated, pairs, strict=True)
        ],
        total=total,
    )


@router.post("", status_code=202)
async def submit_task(req: Annotated[TaskSubmission, Body(...)], repo: RepoDep, runtime: RuntimeDep) -> TaskResponse:
    task_type, payload = await resolve_submission(req, repo, rules_for=runtime.parse_rules_for)
    task = await repo.create_task(task_type=task_type, payload=payload)
    # mode="json": 该日志经 WS 广播时会被 json 序列化, payload 中的 set/enum 等需转为原生类型.
    logger.info("task submitted", task_id=task.id, task_type=task_type, payload=payload.model_dump(mode="json"))
    return await _to_resp(repo, task)


@router.get("/schema")
async def get_task_schema() -> dict:
    return TypeAdapter(TaskSubmission).json_schema()


@router.get("/worker")
async def get_task_worker(runtime: RuntimeDep) -> TaskWorkerResponse:
    return TaskWorkerResponse(paused=runtime.worker.is_paused)


@router.post("/worker/pause")
async def pause_task_worker(runtime: RuntimeDep) -> TaskWorkerResponse:
    runtime.worker.set_paused(True)
    return TaskWorkerResponse(paused=True)


@router.post("/worker/resume")
async def resume_task_worker(runtime: RuntimeDep) -> TaskWorkerResponse:
    runtime.worker.set_paused(False)
    return TaskWorkerResponse(paused=False)


@router.post("/batch")
async def batch_tasks(
    req: Annotated[TaskBatchRequest, Body(...)],
    repo: RepoDep,
    runtime: RuntimeDep,
    config: ConfigDep,
) -> TaskBatchResponse:
    """``task_ids`` 与 status/type 互斥."""
    result = await execute_task_batch(
        action=req.action,
        repo=repo,
        cancel_task=runtime.cancel_task,
        log_dir=config.cold.log_dir,
        task_ids=req.task_ids,
        statuses=req.status,
        task_types=req.type,
    )
    logger.info(
        "tasks batch",
        action=req.action,
        affected=result.affected,
        skipped=result.skipped,
        missing=result.missing,
        submitted=result.submitted,
    )
    return result


async def _resolve_batch_submission(
    submission: TaskSubmission,
    repo: Repository,
    runtime: AppRuntime,
    files_by_id: dict[int, MediaFile],
    known_actors: set[int],
) -> tuple[TaskType, BaseModel] | None:
    """解析单条提交; 目标实体不存在返回 None (计入 missing), 参数级错误照常抛出."""
    if isinstance(submission, ScrapeSubmission):
        media = files_by_id.get(submission.media_id) if submission.media_id is not None else None
        rules = await runtime.parse_rules_for(media.library_id) if media is not None else None
        payload = submission.build_payload(media, rules=rules)
        return None if payload is None else (TaskType.SCRAPE, payload)
    if isinstance(submission, ActorScrapeSubmission):
        if submission.actor_id not in known_actors:
            return None
        return TaskType.ACTOR_SCRAPE, ActorScrapePayload(actor_id=submission.actor_id, use_cache=submission.use_cache)
    return await resolve_submission(submission, repo)


def _batch_dedupe_key(entry: tuple[TaskType, BaseModel]) -> tuple[TaskType, str, int | None] | None:
    """同请求内语义重复的判别键; 其余类型各自独立, 不去重 (键为 None)."""
    task_type, payload = entry
    if task_type is TaskType.SCRAPE:
        assert isinstance(payload, ScrapePayload)
        # 同番号不同文件保留: 每个文件各有一次落库与自动整理
        return TaskType.SCRAPE, payload.number.casefold(), payload.media_file_id
    if task_type is TaskType.ACTOR_SCRAPE:
        assert isinstance(payload, ActorScrapePayload)
        return TaskType.ACTOR_SCRAPE, "", payload.actor_id
    return None


@router.post("/batch/submit", status_code=202)
async def batch_submit_tasks(
    req: TaskBatchSubmitRequest, repo: RepoDep, runtime: RuntimeDep
) -> TaskBatchSubmitResponse:
    """批量提交任务. 逐项解析同单条提交, 同类型合并为一次入队事务.

    ``missing`` 只覆盖目标实体不存在 (404); 路径越界 / 参数互斥等仍是整批中断.
    """
    submissions = req.submissions
    media_ids = {s.media_id for s in submissions if isinstance(s, ScrapeSubmission) and s.media_id is not None}
    files_by_id = (
        {f.id: f for f in await repo.list_media_files(limit=None, ids=sorted(media_ids)) if f.id is not None}
        if media_ids
        else {}
    )
    actor_ids = {s.actor_id for s in submissions if isinstance(s, ActorScrapeSubmission)}
    # 存在性检查借 get_actor_names: 不存在的 id 不出现在结果里.
    known_actors = set(await repo.get_actor_names(sorted(actor_ids))) if actor_ids else set()

    entries: list[tuple[TaskType, BaseModel] | None] = []
    seen: set[tuple[TaskType, str, int | None]] = set()
    missing = 0
    skipped = 0
    for submission in submissions:
        try:
            entry = await _resolve_batch_submission(submission, repo, runtime, files_by_id, known_actors)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            entry = None
        if entry is None:
            missing += 1
            entries.append(None)
            continue
        key = _batch_dedupe_key(entry)
        if key is not None:
            if key in seen:
                skipped += 1
                entries.append(None)
                continue
            seen.add(key)
        entries.append(entry)

    grouped: dict[TaskType, list[BaseModel]] = {}
    for entry in entries:
        if entry is not None:
            grouped.setdefault(entry[0], []).append(entry[1])

    created: dict[TaskType, Iterator[Task]] = {
        task_type: iter(await repo.create_tasks(task_type, payloads)) for task_type, payloads in grouped.items()
    }
    task_ids: list[int] = []
    for entry in entries:
        if entry is None:
            continue
        task = next(created[entry[0]])
        if task.id is not None:
            task_ids.append(task.id)

    logger.info("tasks batch submitted", submitted=len(task_ids), missing=missing, skipped=skipped)
    return TaskBatchSubmitResponse(submitted=len(task_ids), missing=missing, skipped=skipped, task_ids=task_ids)


@router.get("/{task_id}/verify")
async def verify_task(task_id: int, repo: RepoDep) -> TaskVerifyResponse:
    """整理任务产物的定向巡检 (只读): 只扫该任务写出条目的目录, 秒级.

    只有 organize 任务的 result 里带 ``organized_dirs``; 其余类型或为空时 422.
    """
    task = await repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    resp = (await _decorate_tasks(repo, [task], TaskResponse))[0]
    result = resp.result
    if not isinstance(result, OrganizeResult) or not result.organized_dirs:
        raise HTTPException(status_code=422, detail="该任务没有可巡检的产物目录 (仅整理任务带 organized_dirs)")
    payload = task.payload if isinstance(task.payload, dict) else {}
    library_id = payload.get("library_id")
    media_files = await repo.list_media_files(library_id=library_id, limit=None) if library_id else []
    dirs = set(result.organized_dirs)
    registered = {mf.path for mf in media_files if mf.path and Path(mf.path).parent.as_posix() in dirs}
    issues, scanned = verify_task_dirs(result.organized_dirs, registered)
    return TaskVerifyResponse(issues=issues, scanned_dirs=scanned)


@router.get("/{task_id}")
async def get_task(task_id: int, repo: RepoDep) -> TaskResponse:
    task = await repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return await _to_resp(repo, task)


@router.get("/{task_id}/log")
async def get_task_log(
    task_id: int,
    repo: RepoDep,
    config: ConfigDep,
    limit: Annotated[int, Query(ge=1, le=5000, description="Max entries from the end of task.log")] = 5000,
) -> TaskLogPage:
    """任务日志尾部. 记录文件不存在时返回空页."""
    if await repo.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return read_task_log(config.cold.log_dir, task_id, limit=limit)


@router.get("/{task_id}/record")
async def get_task_record(
    task_id: int,
    repo: RepoDep,
    config: ConfigDep,
    include_secrets: Annotated[
        bool, Query(description="Include plaintext cookies/tokens from local secrets snapshot")
    ] = False,
):
    """导出任务记录 (zip). 默认脱敏; include_secrets=true 需本地存在 .secrets.hot.json."""
    task = await repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status not in (TaskStatus.DONE, TaskStatus.FAILED):
        raise HTTPException(status_code=409, detail="只有已结束的任务才能导出任务记录")

    try:
        data = build_record_zip(config.cold.log_dir, task_id, include_secrets=include_secrets)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="该任务没有任务记录") from None
    except PermissionError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    return StreamingResponse(
        iter([data]),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="task-{task_id}-record.zip"'},
    )


# --- 字幕翻译比对 ---


def _decode_translated(raw: bytes) -> tuple[str, list[SrtCue]]:
    """按字幕载荷规则解码并解析 SRT; 失败抛 ``SubtitleValidationError``."""
    text = validate_subtitle_bytes(raw, is_zip=False).text
    return text, parse_srt(text)


def _parse_snapshot(raw: bytes) -> list[SrtCue]:
    return parse_srt(raw.decode("utf-8"))


async def _candidate_hash_matches(path: Path, expected: str) -> bool:
    """候选字幕读盘、解码并按归一文本比较 sha256; 候选不可用只报告 False, 不抛."""
    try:
        raw = await asyncio.to_thread(path.read_bytes)
        text = (await asyncio.to_thread(validate_subtitle_bytes, raw, is_zip=False)).text
    except Exception as error:
        logger.warning("subtitle compare: scan candidate failed", path=str(path), error=str(error))
        return False
    return hashlib.sha256(text.encode("utf-8")).hexdigest() == expected


async def _scan_subtitles_by_hash(
    repo: Repository,
    config: ConfigManager,
    runtime: AppRuntime,
    media: MediaFile,
    library: Library | None,
    expected: str,
) -> Path | None:
    """(c) 扫当前视频目录与链接目录里内容 sha256 匹配的字幕 (只认 .srt)."""
    resolver = ConfigResolver(config.hot, repo)
    naming = (
        await resolver.resolve(NamingConfig, scope=library, library=library)
        if library is not None
        else await resolver.resolve(NamingConfig)
    )
    rules = await runtime.parse_rules.for_library(media.library_id) if runtime.parse_rules is not None else None
    file_info = await asyncio.to_thread(
        parse_file_info, media.path, has_external_subtitle=media.has_external_subtitle, rules=rules
    )
    roots = [Path(media.path)]
    if media.link_path:
        link = Path(media.link_path)
        if await asyncio.to_thread(link.is_file):
            roots.append(link)
    seen: set[Path] = set()
    for root in roots:
        for candidate in await discover_subtitles(root, naming.subtitle_extensions, file_info):
            if candidate in seen or candidate.suffix.lower() != ".srt":
                continue
            seen.add(candidate)
            if await _candidate_hash_matches(candidate, expected):
                return candidate
    return None


async def _locate_translated_file(
    repo: Repository,
    config: ConfigManager,
    runtime: AppRuntime,
    task_id: int,
    payload: SubtitleFetchPayload,
    result: SubtitleFetchResult,
    written: Sequence[SubtitleFileOutcome],
) -> Path:
    """译文定位四步: 记录路径 → 重算目标 → 内容哈希扫描 → 404."""
    for entry in written:
        if entry.path is None:
            continue
        recorded = Path(entry.path)
        if await asyncio.to_thread(recorded.is_file):
            return recorded
        media = await repo.get_media_file(entry.media_file_id)
        if media is None:
            logger.warning(
                "subtitle compare: media file row missing", task_id=task_id, media_file_id=entry.media_file_id
            )
            raise HTTPException(status_code=404, detail="译文字幕文件不存在")
        library = await repo.get_library(media.library_id)
        metadata = await repo.get_metadata(payload.metadata_id)
        if library is None or metadata is None:
            logger.warning(
                "subtitle compare: library or metadata row missing, skip recompute",
                task_id=task_id,
                media_file_id=entry.media_file_id,
            )
        else:
            try:
                resolved = await resolve_subtitle_target(
                    repo,
                    config.hot,
                    media,
                    metadata,
                    subtitle_source=recorded,
                    safe_dirs=runtime.safe_dirs,
                    parse_rules=runtime.parse_rules,
                    placeholders=runtime.factory.placeholder_specs(),
                )
            except Exception as error:
                logger.warning(
                    "subtitle compare: recompute target failed",
                    task_id=task_id,
                    media_file_id=entry.media_file_id,
                    error=str(error),
                )
            else:
                if await asyncio.to_thread(resolved.target.is_file):
                    return resolved.target
        if result.content_sha256:
            scanned = await _scan_subtitles_by_hash(repo, config, runtime, media, library, result.content_sha256)
            if scanned is not None:
                return scanned
    raise HTTPException(status_code=404, detail="译文字幕文件不存在")


async def _resolve_original_cues(
    config: ConfigManager,
    runtime: AppRuntime,
    task_id: int,
    result: SubtitleFetchResult,
) -> tuple[list[SrtCue], Literal["snapshot", "ref_download", "missing"]]:
    """原文三步: 任务目录快照 → 按候选 ref 重下 → missing."""
    snapshot = task_dir_for(config.cold.log_dir, task_id) / "subtitle" / "orig.srt"
    if await asyncio.to_thread(snapshot.is_file):
        try:
            raw = await asyncio.to_thread(snapshot.read_bytes)
            return await asyncio.to_thread(_parse_snapshot, raw), "snapshot"
        except Exception as error:
            logger.warning("subtitle compare: snapshot unreadable, fall back", task_id=task_id, error=str(error))

    source_config = None
    if result.candidate_ref and result.source:
        source_config = next(
            (
                source
                for source in config.hot.subtitle.sources
                if source.id == result.source and source.enabled and source.allow_download
            ),
            None,
        )
    if source_config is None or not result.candidate_ref or not result.source:
        return [], "missing"

    built = build_subtitle_sources(runtime.web_client, [source_config])
    source = next((s for s in built if s.source_id == result.source), built[0] if built else None)
    if source is None:
        return [], "missing"
    try:
        source.validate_ref(result.candidate_ref)
    except SubtitleSourceError:
        raise HTTPException(status_code=422, detail="候选定位无效") from None
    state = runtime.subtitle_source_state
    if state.is_cooling(source.source_id, cookie=source_config.cookie):
        return [], "missing"

    candidate = SubtitleCandidate(
        source_id=result.source,
        language=SubtitleLanguage.OTHER,
        origin=SubtitleOrigin.NATIVE_FOREIGN,
        fmt="srt",
        ref=result.candidate_ref,
    )
    try:
        downloaded = await retry_subtitle_transport(lambda: source.download(candidate))
    except SubtitleQuotaExceededError as error:
        state.cooldown(source.source_id, source_config.quota_cooldown_seconds, cookie=source_config.cookie)
        logger.warning(
            "subtitle compare: redownload quota exceeded", task_id=task_id, source=source.source_id, error=str(error)
        )
        raise HTTPException(status_code=502, detail="原文字幕重新下载失败") from None
    except RequestError as error:
        state.cooldown(source.source_id, source_config.cooldown_seconds, cookie=source_config.cookie)
        logger.warning(
            "subtitle compare: redownload transport failed", task_id=task_id, source=source.source_id, error=str(error)
        )
        raise HTTPException(status_code=502, detail="原文字幕重新下载失败") from None
    except (SubtitleValidationError, SubtitleSourceError) as error:
        logger.warning(
            "subtitle compare: redownload source error", task_id=task_id, source=source.source_id, error=str(error)
        )
        raise HTTPException(status_code=502, detail="原文字幕重新下载失败") from None
    except Exception as error:
        logger.warning(
            "subtitle compare: redownload failed", task_id=task_id, source=source.source_id, error=str(error)
        )
        raise HTTPException(status_code=502, detail="原文字幕重新下载失败") from None
    try:
        cues = await asyncio.to_thread(parse_srt, downloaded.text)
    except SubtitleValidationError as error:
        logger.warning(
            "subtitle compare: redownload parse failed", task_id=task_id, source=source.source_id, error=str(error)
        )
        raise HTTPException(status_code=502, detail="原文字幕重新下载失败") from None
    return cues, "ref_download"


@router.get("/{task_id}/subtitle-compare")
async def get_task_subtitle_compare(
    task_id: int, repo: RepoDep, config: ConfigDep, runtime: RuntimeDep
) -> SubtitleCompareResponse:
    """翻译任务的逐 cue 原文/译文比对; 原文优先任务目录快照, 缺失按候选 ref 重下."""
    task = await repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.type != TaskType.SUBTITLE_FETCH:
        raise HTTPException(status_code=422, detail="该任务没有可比的翻译结果")
    try:
        result = SubtitleFetchResult.model_validate(task.result)
    except ValidationError:
        raise HTTPException(status_code=422, detail="该任务没有可比的翻译结果") from None
    if result.translated is not True:
        raise HTTPException(status_code=422, detail="该任务没有可比的翻译结果")
    written = [entry for entry in result.files if entry.status == "written"]
    if not written:
        raise HTTPException(status_code=422, detail="该任务没有可比的翻译结果")
    try:
        payload = SubtitleFetchPayload.model_validate(task.payload)
    except ValidationError:
        raise HTTPException(status_code=422, detail="该任务没有可比的翻译结果") from None

    hit_path = await _locate_translated_file(repo, config, runtime, task_id, payload, result, written)
    raw = await asyncio.to_thread(hit_path.read_bytes)
    try:
        text, translated_cues = await asyncio.to_thread(_decode_translated, raw)
    except SubtitleValidationError:
        raise HTTPException(status_code=422, detail="译文字幕解析失败") from None
    if result.content_sha256 and hashlib.sha256(text.encode("utf-8")).hexdigest() != result.content_sha256:
        raise HTTPException(status_code=409, detail="译文字幕已被后续任务覆盖")

    orig_cues, orig_source = await _resolve_original_cues(config, runtime, task_id, result)
    if orig_source == "missing":
        cues: list[SubtitleCompareCue] = []
    else:
        if len(orig_cues) != len(translated_cues) or any(
            orig.index != trans.index for orig, trans in zip(orig_cues, translated_cues, strict=True)
        ):
            raise HTTPException(status_code=422, detail="原文字幕与译文字幕 cue 序号不一致")
        cues = [
            SubtitleCompareCue(index=trans.index, timecode=trans.timecode, orig=orig.text, translated=trans.text)
            for orig, trans in zip(orig_cues, translated_cues, strict=True)
        ]
    return SubtitleCompareResponse(
        task_id=task_id,
        metadata_id=result.metadata_id,
        source=result.source,
        orig_language=str(result.original_language) if result.original_language else result.raw_language,
        translated_language=str(result.language) if result.language else None,
        translated=result.translated,
        translated_path=str(hit_path),
        orig_source=orig_source,
        cues=cues,
    )
