"""SUBTITLE_FETCH: 在线字幕搜索/下载与 AI 翻译, 按番号全局选档后逐文件落盘.

重试预算集中在 handler (``_retry`` 只兜 ``RequestError``, 源内单次尝试); 冷却状态按
``(source_id, cookie 指纹)`` 存在会话级 ``SubtitleSourceState``. 候选级失败只记 warning,
全部候选/档失败才把文件置 ``failed``.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import tempfile
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import structlog

from ..config import NamingConfig
from ..config.overrides import ConfigResolver
from ..crawlers.subtitle import (
    SubtitleCandidate,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSource,
    SubtitleSourceState,
    chinese_language_rank,
)
from ..crawlers.subtitle.avsubtitles import AVSubtitlesSource
from ..crawlers.subtitle.srt import SrtCue, apply_translated_chunk, chunk_srt, parse_srt, render_srt
from ..crawlers.subtitle.subtitlecat import SubtitleCatSource
from ..crawlers.subtitle.validator import validate_srt_text
from ..db.parse_rules import ParseRuleProvider
from ..enums import ActorGender, Language
from ..net import RequestError
from ..observability.recorder import get_recorder
from ..organize import discover_subtitles, resolve_subtitle_path
from ..organize.template import PluginPlaceholder
from ..parsing import FileInfo, ParseRuleSet, parse_file_info
from ..utils.threads import existing_disk_path
from ._common import refresh_external_subtitle
from .models import SubtitleFetchPayload, SubtitleFetchResult, SubtitleFileOutcome
from .protocol import TaskHandler, TaskResult

if TYPE_CHECKING:
    from ..config import HotSettings, SubtitleSourceConfig
    from ..db.models import Library, MediaFile, Metadata
    from ..db.repository import Repository
    from ..llm import LLMTranslator
    from ..net.http import WebClient

logger = structlog.get_logger()

_TRANSPORT_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0)
"""传输错误的退避间隔; 预算只在 handler, 源内一律单次尝试."""

_SOURCE_CLASSES: Mapping[str, type[SubtitleSource]] = {
    "avsubtitles": AVSubtitlesSource,
    "subtitlecat": SubtitleCatSource,
}

_CHINESE_LANGUAGES = frozenset({SubtitleLanguage.ZH, SubtitleLanguage.ZH_CN, SubtitleLanguage.ZH_TW})

type _Tier = Literal["native", "foreign", "machine"]
"""候选所属的选择档位; 决定结果字段赋值表 (设计 §3.3) 与是否送译."""


def build_subtitle_sources(web_client: WebClient, configs: Sequence[SubtitleSourceConfig]) -> list[SubtitleSource]:
    """仅 ``enabled && allow_download`` 的配置按原顺序构造内置源 (robots 显式确认开关)."""
    return [
        _SOURCE_CLASSES[config.kind](web_client, config)
        for config in configs
        if config.enabled and config.allow_download
    ]


async def retry_subtitle_transport[T](operation: Callable[[], Awaitable[T]]) -> T:
    """传输错误按退避重试; 其余异常 (配额/校验/源错误) 立即穿透."""
    attempts = len(_TRANSPORT_RETRY_DELAYS) + 1
    for index in range(attempts):
        try:
            return await operation()
        except RequestError:
            if index == attempts - 1:
                raise
            await asyncio.sleep(_TRANSPORT_RETRY_DELAYS[index])
    raise AssertionError("unreachable")


@dataclass(frozen=True, slots=True)
class _ResolvedTarget:
    """单个媒体文件的目标字幕路径与解析上下文."""

    target: Path
    library: Library
    file_info: FileInfo


def _parse_and_resolve_target(
    library: Library,
    metadata: Metadata,
    media: MediaFile,
    video: Path,
    link: Path | None,
    *,
    subtitle_source: Path,
    rules: ParseRuleSet | None,
    actor_genders: Mapping[str, ActorGender],
    naming: NamingConfig,
    safe_dirs: Sequence[Path] | None,
    placeholders: Mapping[str, PluginPlaceholder] | None,
) -> tuple[FileInfo, Path]:
    """同步段: 解析文件相位并渲染目标路径 (经 ``asyncio.to_thread`` 卸载出事件循环)."""
    file_info = parse_file_info(media.path, has_external_subtitle=media.has_external_subtitle, rules=rules)
    target = resolve_subtitle_path(
        library,
        metadata,
        subtitle_source,
        video_dir=video.parent,
        link_dir=link.parent if link is not None else None,
        link_name=link.stem if link is not None else None,
        video_name=video.stem,
        video_dest=video,
        source_path=video,
        file_info=file_info,
        safe_dirs=safe_dirs,
        actor_genders=actor_genders,
        naming=naming,
        placeholders=placeholders,
        category_mapping=naming.category_mapping,
        category_rules=naming.category_rules,
    )
    return file_info, target


async def resolve_subtitle_target(
    repo: Repository,
    hot: HotSettings,
    media: MediaFile,
    metadata: Metadata,
    *,
    subtitle_source: Path,
    safe_dirs: Sequence[Path] | None = (),
    parse_rules: ParseRuleProvider | None = None,
    placeholders: Mapping[str, PluginPlaceholder] | None = None,
) -> _ResolvedTarget:
    """解析媒体文件的字幕目标路径; 库缺失或模板越界抛 ``ValueError`` 等异常."""
    if media.library_id is None:
        raise ValueError("媒体库不存在")
    library = await repo.get_library(media.library_id)
    if library is None:
        raise ValueError("媒体库不存在")
    video = Path(media.path)
    rules = await parse_rules.for_library(media.library_id) if parse_rules is not None else None
    # link_path 只在磁盘文件存在时采用, 陈旧链接回退视频侧 (同 NFO 重写读取侧口径)
    link = await existing_disk_path(Path(media.link_path)) if media.link_path else None
    actor_genders = {actor.name: actor.gender for actor in await repo.get_actors_by_names(metadata.actors)}
    naming = await ConfigResolver(hot, repo).resolve(NamingConfig, scope=library, library=library)
    file_info, target = await asyncio.to_thread(
        _parse_and_resolve_target,
        library,
        metadata,
        media,
        video,
        link,
        subtitle_source=subtitle_source,
        rules=rules,
        actor_genders=actor_genders,
        naming=naming,
        safe_dirs=safe_dirs,
        placeholders=placeholders,
    )
    return _ResolvedTarget(target=target, library=library, file_info=file_info)


@dataclass
class _Scored:
    """带聚合上下文的候选: 源序用于档内排序, order 是跨源收集顺序."""

    source_index: int
    order: int
    candidate: SubtitleCandidate


@dataclass
class _Hit:
    """选定并已就绪的候选: 正文已下载校验, 档2 已完成翻译.

    ``original`` 是翻译前原文, ``content`` 是最终落盘文本 (档2 为译文).
    """

    candidate: SubtitleCandidate
    content: str
    original: str
    tier: _Tier


@dataclass
class _FetchOutcome:
    """一次候选选择的整体结果; ``last_error`` 供全部失败时写文件 outcome."""

    hit: _Hit | None
    attempted: bool
    llm_unavailable: bool
    last_error: str


@dataclass
class _FilePlan:
    """单个媒体文件的目标解析结果."""

    media: MediaFile
    library: Library
    target: Path
    file_info: FileInfo


class SubtitleFetchHandler(TaskHandler[SubtitleFetchPayload, SubtitleFetchResult]):
    def __init__(
        self,
        repo: Repository,
        hot: HotSettings,
        web_client: WebClient,
        safe_dirs: Sequence[Path] | None = (),
        *,
        parse_rules: ParseRuleProvider | None = None,
        translator: LLMTranslator | None = None,
        subtitle_source_state: SubtitleSourceState | None = None,
        placeholder_specs: Callable[[], Mapping[str, PluginPlaceholder]] | None = None,
    ) -> None:
        super().__init__(payload_t=SubtitleFetchPayload, result_t=SubtitleFetchResult)
        self._repo = repo
        self._hot = hot
        self._web_client = web_client
        self._safe_dirs = safe_dirs
        self._parse_rules = parse_rules
        self._translator = translator
        # 会话级冷却状态由 runtime 持有并跨热重载复用; 精简构造 (测试) 自建.
        self._state = subtitle_source_state if subtitle_source_state is not None else SubtitleSourceState()
        self._placeholder_specs = placeholder_specs

    def _placeholders(self) -> Mapping[str, PluginPlaceholder]:
        return self._placeholder_specs() if self._placeholder_specs is not None else {}

    async def _retry[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        """传输错误按退避重试; 其余异常 (配额/校验/源错误) 立即穿透."""
        return await retry_subtitle_transport(operation)

    # --- 处理流程 ---

    async def handle(self, payload: SubtitleFetchPayload) -> TaskResult[SubtitleFetchResult]:
        metadata = await self._repo.get_metadata(payload.metadata_id)
        if metadata is None:
            return TaskResult(success=False, error=f"元数据 {payload.metadata_id} 不存在")
        media_files = await self._repo.get_media_by_metadata_id(payload.metadata_id)
        if not media_files:
            return TaskResult(
                success=True, result=SubtitleFetchResult(metadata_id=payload.metadata_id, skipped="no_media")
            )

        existing_policy = (
            payload.existing_policy if payload.existing_policy is not None else self._hot.subtitle.existing_policy
        )
        translate_foreign = (
            payload.translate_foreign
            if payload.translate_foreign is not None
            else self._hot.subtitle.translate_foreign_subtitles
        )
        configured = [config for config in self._hot.subtitle.sources if config.enabled and config.allow_download]
        if not configured:
            return TaskResult(success=False, error="未启用可用字幕源")
        sources = build_subtitle_sources(self._web_client, configured)
        available = [
            source for source in sources if not self._state.is_cooling(source.config.id, cookie=source.config.cookie)
        ]
        if not available:
            return TaskResult(success=False, error="字幕源冷却中，请稍后再试或更换/填写 Cookie")

        outcomes: list[SubtitleFileOutcome] = []
        plans: list[_FilePlan] = []
        for media in media_files:
            plan, failure = await self._plan_file(metadata, media)
            if failure is not None or plan is None:
                outcomes.append(failure if failure is not None else self._failed_outcome(media, "目标解析失败"))
                continue
            if existing_policy == "skip" and await self._already_present(plan):
                outcomes.append(
                    SubtitleFileOutcome(media_file_id=self._media_id(media), status="skipped", reason="existing")
                )
                continue
            plans.append(plan)

        preference = self._hot.subtitle.language_preference
        fetched: _FetchOutcome | None = None
        if plans:
            fetched = await self._fetch_candidate(available, metadata.number, translate_foreign, preference)
            if fetched.hit is None:
                if fetched.attempted:
                    reason = fetched.last_error or "字幕下载或校验全部失败"
                    outcomes.extend(self._failed_outcome(plan.media, reason) for plan in plans)
                    result = SubtitleFetchResult(metadata_id=payload.metadata_id, files=outcomes)
                    # 已有 skipped 文件时属 §7 的逐文件混合结果, 不因其余文件失败判整体失败
                    if any(outcome.status == "skipped" for outcome in outcomes):
                        return TaskResult(success=True, result=result)
                    return TaskResult(success=False, error="字幕下载或校验全部失败", result=result)
                skipped = "llm_unavailable" if fetched.llm_unavailable else "no_candidate"
                return TaskResult(
                    success=True,
                    result=SubtitleFetchResult(metadata_id=payload.metadata_id, files=outcomes, skipped=skipped),
                )
            await self._write_plans(plans, fetched.hit, outcomes)

        has_written = any(outcome.status == "written" for outcome in outcomes)
        has_skipped = any(outcome.status == "skipped" for outcome in outcomes)
        hit = fetched.hit if fetched is not None else None
        translated = hit is not None and hit.tier == "foreign"
        if hit is not None and translated and has_written:
            self._write_original_snapshot(hit)
        content_sha256 = (
            hashlib.sha256(hit.content.encode("utf-8")).hexdigest()
            if hit is not None and translated and has_written
            else None
        )
        result = SubtitleFetchResult(
            metadata_id=payload.metadata_id,
            source=hit.candidate.source_id if hit else None,
            # 档2 落盘的是译文, 结果语言是目标语言; 其余档用候选自己的语言 (赋值表 §3.3)
            language=(SubtitleLanguage(preference) if hit.tier == "foreign" else hit.candidate.language)
            if hit
            else None,
            origin=hit.candidate.origin if hit else None,
            translated=translated,
            raw_language=(hit.candidate.raw_language or None) if hit else None,
            candidate_ref=hit.candidate.ref if hit else None,
            content_sha256=content_sha256,
            original_language=hit.candidate.language if hit else None,
            files=outcomes,
        )
        if not (has_written or has_skipped):
            failed = [outcome for outcome in outcomes if outcome.status == "failed"]
            if failed:
                return TaskResult(success=False, error=failed[0].reason or "字幕写入全部失败", result=result)
        return TaskResult(success=has_written or has_skipped, result=result)

    async def _write_plans(self, plans: Sequence[_FilePlan], hit: _Hit, outcomes: list[SubtitleFileOutcome]) -> None:
        """同一候选落盘到每个待写文件; 单文件失败不影响其它文件."""
        for plan in plans:
            outcome = await self._write_target(plan, hit.content)
            outcomes.append(outcome)
            if outcome.status != "written":
                continue
            try:
                await refresh_external_subtitle(self._repo, plan.media, plan.library, consume_path=plan.target)
            except Exception as error:
                logger.warning(
                    "subtitle refresh failed",
                    media_file_id=plan.media.id,
                    target=str(plan.target),
                    error=str(error),
                )

    # --- 目标解析与 skip 判定 ---

    async def _plan_file(
        self, metadata: Metadata, media: MediaFile
    ) -> tuple[_FilePlan | None, SubtitleFileOutcome | None]:
        """解析单个文件的目标路径; 库缺失或模板越界返回 failed outcome."""
        video = Path(media.path)
        try:
            resolved = await resolve_subtitle_target(
                self._repo,
                self._hot,
                media,
                metadata,
                subtitle_source=Path(f"{video.stem}.srt"),
                safe_dirs=self._safe_dirs,
                parse_rules=self._parse_rules,
                placeholders=self._placeholders(),
            )
        except Exception as error:
            logger.warning("subtitle target resolve failed", media_file_id=media.id, error=str(error))
            return None, self._failed_outcome(media, str(error))
        return (
            _FilePlan(
                media=media,
                library=resolved.library,
                target=resolved.target,
                file_info=resolved.file_info,
            ),
            None,
        )

    async def _already_present(self, plan: _FilePlan) -> bool:
        """skip 判据: 目标已存在, 或视频目录/目标目录经番号+CD 配对命中该视频自己的字幕.

        不使用目录级 ``has_external_subtitle`` (同目录其它影片的字幕会误判).
        """
        video = Path(plan.media.path)
        if plan.target.exists():
            return True
        extensions = plan.library.subtitle_extensions
        if await discover_subtitles(video, extensions, plan.file_info):
            return True
        return plan.target.parent != video.parent and bool(
            await discover_subtitles(plan.target, extensions, plan.file_info)
        )

    # --- 候选收集与选择 ---

    async def _fetch_candidate(
        self,
        sources: Sequence[SubtitleSource],
        number: str,
        translate_foreign: bool,
        preference: Literal[Language.ZH_CN, Language.ZH_TW],
    ) -> _FetchOutcome:
        """先全源收集后分档选择; 同一候选下载/翻译失败落到同档下一个."""
        collected = await self._collect_candidates(sources, number)
        if not collected:
            return _FetchOutcome(hit=None, attempted=False, llm_unavailable=False, last_error="")
        by_id = {source.source_id: source for source in sources}

        tier_native = [item for item in collected if self._in_tier(item, "native")]
        tier_native.sort(key=lambda item: self._native_sort_key(item, preference))
        tier_foreign = (
            [item for item in collected if self._in_tier(item, "foreign")]
            if translate_foreign and self._translator is not None
            else []
        )
        tier_foreign.sort(key=lambda item: self._foreign_sort_key(item))
        tier_machine = [item for item in collected if self._in_tier(item, "machine")]
        tier_machine.sort(key=lambda item: (item.source_index, item.order))
        # LLM 不可用时档2不参与; 仅当此外再无候选时才报 llm_unavailable
        llm_unavailable = (
            self._translator is None
            and translate_foreign
            and bool([item for item in collected if self._in_tier(item, "foreign")])
            and not tier_machine
        )

        cooling: set[str] = set()
        attempted = False
        last_error = ""
        tiers: tuple[tuple[_Tier, list[_Scored]], ...] = (
            ("native", tier_native),
            ("foreign", tier_foreign),
            ("machine", tier_machine),
        )
        for tier, items in tiers:
            for item in items:
                if item.candidate.source_id in cooling:
                    continue
                source = by_id.get(item.candidate.source_id)
                if source is None:
                    logger.warning("subtitle candidate has unknown source", source_id=item.candidate.source_id)
                    continue
                attempted = True
                hit, skip_source, error = await self._try_candidate(source, item.candidate, tier)
                if error:
                    last_error = error
                if hit is not None:
                    return _FetchOutcome(hit=hit, attempted=True, llm_unavailable=False, last_error=last_error)
                if skip_source:
                    cooling.add(item.candidate.source_id)
        return _FetchOutcome(
            hit=None, attempted=attempted, llm_unavailable=llm_unavailable and not attempted, last_error=last_error
        )

    def _in_tier(self, item: _Scored, tier: _Tier) -> bool:
        candidate = item.candidate
        match tier:
            case "native":
                return candidate.origin is SubtitleOrigin.NATIVE_CHINESE and candidate.language in _CHINESE_LANGUAGES
            case "foreign":
                return candidate.origin is SubtitleOrigin.NATIVE_FOREIGN and candidate.language in (
                    SubtitleLanguage.JA,
                    SubtitleLanguage.EN,
                )
            case "machine":
                return candidate.origin is SubtitleOrigin.MACHINE

    def _native_sort_key(
        self, item: _Scored, preference: Literal[Language.ZH_CN, Language.ZH_TW]
    ) -> tuple[int, int, bool, float, int]:
        rank = chinese_language_rank(item.candidate.language, preference)
        return (
            rank if rank is not None else len(_CHINESE_LANGUAGES),
            item.source_index,
            item.candidate.score is None,
            -(item.candidate.score or 0.0),
            item.order,
        )

    def _foreign_sort_key(self, item: _Scored) -> tuple[int, int, bool, float, int]:
        return (
            0 if item.candidate.language is SubtitleLanguage.JA else 1,
            item.source_index,
            item.candidate.score is None,
            -(item.candidate.score or 0.0),
            item.order,
        )

    async def _collect_candidates(self, sources: Sequence[SubtitleSource], number: str) -> list[_Scored]:
        """逐可用源搜索并聚合; 配额/传输失败按源冷却, 其余失败只记 warning."""
        collected: list[_Scored] = []
        for index, source in enumerate(sources):
            config = source.config
            try:
                found = await self._retry(partial(source.search, number))
            except SubtitleQuotaExceededError as error:
                self._cooldown(config, quota=True, error=error)
                continue
            except RequestError as error:
                self._cooldown(config, quota=False, error=error)
                continue
            except Exception as error:
                logger.warning("subtitle search failed", source=config.id, error=str(error))
                continue
            start = len(collected)
            collected.extend(
                _Scored(source_index=index, order=start + offset, candidate=item) for offset, item in enumerate(found)
            )
        return collected

    async def _try_candidate(
        self, source: SubtitleSource, candidate: SubtitleCandidate, tier: _Tier
    ) -> tuple[_Hit | None, bool, str]:
        """下载→(档2)翻译→就绪; 失败返回 (None, 是否跳过该源, 失败原因)."""
        config = source.config
        try:
            subtitle = await self._retry(lambda: source.download(candidate))
        except SubtitleQuotaExceededError as error:
            self._cooldown(config, quota=True, error=error)
            return None, True, str(error)
        except RequestError as error:
            self._cooldown(config, quota=False, error=error)
            return None, True, str(error)
        except Exception as error:
            # SubtitleValidationError / SubtitleSourceError 等不重试、不冷却, 只记 warning
            logger.warning(
                "subtitle candidate failed",
                source=config.id,
                title=candidate.title,
                error=str(error),
            )
            return None, False, str(error)

        content = subtitle.text
        original = subtitle.text
        if tier == "foreign":
            translated = await self._translate(content)
            if translated is None:
                logger.warning("subtitle translation failed", source=config.id, title=candidate.title)
                return None, False, "字幕翻译失败"
            content = translated
        return _Hit(candidate=candidate, content=content, original=original, tier=tier), False, ""

    def _cooldown(self, config: SubtitleSourceConfig, *, quota: bool, error: Exception) -> None:
        seconds = config.quota_cooldown_seconds if quota else config.cooldown_seconds
        self._state.cooldown(config.id, seconds, cookie=config.cookie)
        logger.warning(
            "subtitle source cooling down",
            source=config.id,
            seconds=seconds,
            quota=quota,
            error=str(error),
        )

    async def _translate(self, text: str) -> str | None:
        """按 cue 分块送译并重拼; 任一块失败该候选翻译失败."""
        assert self._translator is not None
        preference = self._hot.subtitle.language_preference
        try:
            cues = parse_srt(text)
            merged: list[SrtCue] = []
            for chunk in chunk_srt(cues):
                translated = await self._translator.translate_subtitle(render_srt(chunk), preference)
                if not translated:
                    return None
                merged.extend(apply_translated_chunk(chunk, translated))
            return validate_srt_text(render_srt(merged))
        except Exception as error:
            logger.warning("subtitle translation pipeline failed", error=str(error))
            return None

    # --- 落盘 ---

    async def _write_target(self, plan: _FilePlan, content: str) -> SubtitleFileOutcome:
        """同目录临时文件 + 原子替换写目标; 失败清理临时文件, 不影响其它文件.

        新建目标给 0644 (mkstemp 默认 0600, replace 保留 inode 权限, Emby/Jellyfin 与宿主机
        其它账号会读不到); 覆盖已有目标时沿用原权限.
        """
        target = plan.target
        media_id = self._media_id(plan.media)
        tmp_name: str | None = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            mode = target.stat().st_mode & 0o777 if target.exists() else 0o644
            descriptor, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(content)
            Path(tmp_name).chmod(mode)
            Path(tmp_name).replace(target)
            tmp_name = None
        except Exception as error:
            logger.warning("subtitle write failed", target=str(target), error=str(error))
            return SubtitleFileOutcome(media_file_id=media_id, status="failed", reason=f"字幕写盘失败: {error}")
        finally:
            if tmp_name is not None:
                Path(tmp_name).unlink(missing_ok=True)
        return SubtitleFileOutcome(media_file_id=media_id, status="written", path=str(target))

    def _write_original_snapshot(self, hit: _Hit) -> None:
        """把翻译前原文写入任务目录 ``subtitle/orig.srt``; 失败只 warning, 不影响任务结果."""
        rec = get_recorder()
        if rec is None:
            return
        dest = rec.root / "subtitle" / "orig.srt"
        tmp_name: str | None = None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            descriptor, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".orig.", suffix=".tmp")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(hit.original)
            Path(tmp_name).replace(dest)
            tmp_name = None
        except Exception as error:
            logger.warning("subtitle original snapshot failed", error=str(error))
        finally:
            if tmp_name is not None:
                Path(tmp_name).unlink(missing_ok=True)

    # --- 小工具 ---

    @staticmethod
    def _media_id(media: MediaFile) -> int:
        assert media.id is not None
        return media.id

    def _failed_outcome(self, media: MediaFile, reason: str) -> SubtitleFileOutcome:
        return SubtitleFileOutcome(media_file_id=self._media_id(media), status="failed", reason=reason)
