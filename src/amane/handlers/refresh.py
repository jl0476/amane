from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from ..db import TaskType
from ..db.parse_rules import ParseRuleProvider
from ..library import MEDIA_EXTENSIONS, InventoryStore, LibraryHit, LibraryScan, OrphanScan, scan_inventory
from ..parsing import ParseRuleSet, parse_file_info
from ..utils.path import nfc_path, path_is_under
from ..utils.path import path_key as path_key_of
from ..utils.threads import path_exists, path_is_dir
from ._common import register_media_file
from .models import RefreshPayload, RefreshResult, ScanMode, ScrapePayload
from .protocol import FollowupTask, TaskHandler, TaskResult

if TYPE_CHECKING:
    from ..db.models import MediaFile
    from ..db.repository import Repository

logger = structlog.get_logger()

_WALK_LOG_EVERY = 500


class RefreshHandler(TaskHandler[RefreshPayload, RefreshResult]):
    """扫描增删 MediaFile; 整库范围时顺带把清理清单写入清单存放."""

    def __init__(
        self,
        repo: Repository,
        media_extensions: Sequence[str] | None = None,
        inventory_store: InventoryStore | None = None,
        *,
        parse_rules: ParseRuleProvider | None = None,
    ):
        super().__init__(payload_t=RefreshPayload, result_t=RefreshResult)
        self._repo = repo
        self._media_extensions = frozenset(media_extensions) if media_extensions else MEDIA_EXTENSIONS
        self._inventory_store = inventory_store
        self._parse_rules = parse_rules

    async def handle(self, payload: RefreshPayload) -> TaskResult[RefreshResult]:
        scan_dir = Path(payload.path)
        if not await path_is_dir(scan_dir):
            return TaskResult(success=False, error=f"不是目录: {payload.path}")

        library = await self._repo.get_library(payload.library_id)
        library_root = Path(library.path) if library is not None else scan_dir
        scan = LibraryScan(
            patterns=payload.patterns,
            trailer_pattern=library.trailer_pattern if library is not None else None,
            blacklist_patterns=library.blacklist_patterns if library is not None else None,
            exclude_dirs=library.exclude_dirs if library is not None else None,
            exclude_root=library_root,
            min_file_size=library.min_file_size if library is not None else 0,
            media_extensions=self._media_extensions,
            subtitle_extensions=library.subtitle_extensions if library is not None else None,
        )

        added = removed = scrape = subtitles = 0

        existing = await self._repo.list_media_files(library_id=payload.library_id, limit=None)
        existing_by_path = {nfc_path(f.path): f for f in existing}

        if payload.scan:
            want_add = ScanMode.add in payload.scan
            want_remove = ScanMode.remove in payload.scan
            # add 与 remove 同时启用: 一次遍历收集 seen, 再做集合差.
            # 仅 remove: 不对整树 glob, 对库内记录逐条 exists (O(索引) 而非 O(磁盘树)).
            seen: set[str] | None = set() if want_add and want_remove else None

            # 扫描磁盘并注册未见过的媒体.
            if want_add:
                logger.info("scan walking started", path=payload.path)
                walked = 0
                # 与清理清单共用一趟遍历: 媒体命中用于增删, 无效文件与空目录顺手进清单.
                inventory = await scan_inventory(
                    scan_dir,
                    library_id=payload.library_id,
                    library_root=library_root,
                    recursive=payload.recursive if payload.recursive is not None else True,
                    patterns=payload.patterns or [],
                    scan=scan,
                    collect_media=True,
                    orphan_scan=(
                        OrphanScan.from_library(
                            library_root=library_root,
                            scope_dir=scan_dir,
                            subtitle_extensions=library.subtitle_extensions,
                            trailer_pattern=library.trailer_pattern,
                            patterns=payload.patterns or [],
                            media_extensions=self._media_extensions,
                        )
                        if library is not None
                        else None
                    ),
                )
                if library is not None and self._inventory_store is not None and inventory.scope_path is None:
                    # 子目录范围的巡检不代表整库, 因此不覆盖面板用的清单.
                    self._inventory_store.put(inventory)
                for hit in inventory.media_hits:
                    file_path = hit.path
                    path_key = nfc_path(str(file_path))
                    walked += 1
                    if seen is not None:
                        seen.add(path_key)
                    if walked % _WALK_LOG_EVERY == 0:
                        logger.info("scan walking", path=payload.path, seen=walked, added=added)
                    if path_key not in existing_by_path:
                        media = await register_media_file(self._repo, payload.library_id, file_path, library=library)
                        existing_by_path[path_key] = media
                        added += 1
                    else:
                        subtitles += await self._sync_external_subtitle(existing_by_path[path_key], hit)
                if added:
                    logger.info("new files discovered", path=payload.path, count=added)

            # 删除索引中已不存在的记录.
            if want_remove:
                # 失效候选按扫描范围收敛: 整库扫描 (path=库根) 时为全部索引行, 与基线一致
                # (含库根外的陈旧行); 子目录扫描时只判定该子树, 范围外行不是本次遍历的对象.
                # 被库排除目录挡住的行同样不判定 —— 排除语义是「不在扫描范围」, 不是「已失效」.
                if seen is not None:
                    strict_subtree = path_key_of(payload.path) != path_key_of(library_root)
                    missing = [
                        f
                        for f in existing
                        if nfc_path(f.path) not in seen
                        and (not strict_subtree or path_is_under(f.path, payload.path))
                        and not scan.is_excluded(Path(f.path))
                    ]
                else:
                    missing = []
                    for f in existing:
                        still_there = await path_exists(Path(f.path))
                        if not still_there:
                            missing.append(f)
                if missing:
                    logger.info("remove invalid db entries", count=len(missing))
                    for media in missing:
                        assert media.id is not None
                        await self._repo.delete_media_file(media.id)
                    removed += len(missing)

        media_files_all = await self._repo.list_media_files(
            library_id=payload.library_id, status=payload.scrape, limit=None
        )
        # 扇出与失效判定同一扫描范围口径: 整库扫描时为全部待刮; 子目录扫描时只扇出该子树内的行,
        # 否则多路径作业复跑会对范围外的待刮文件重复派生 SCRAPE (TaskLink 的去重键不跨父).
        strict_subtree = path_key_of(payload.path) != path_key_of(library_root)
        media_files = [f for f in media_files_all if not strict_subtree or path_is_under(f.path, payload.path)]

        # 扇出 SCRAPE; 只描述后继, 由完成事务创建.
        followups = []
        rules: ParseRuleSet | None = (
            await self._parse_rules.for_library(payload.library_id) if self._parse_rules is not None else None
        )
        for f in media_files:
            parsed = parse_file_info(f.path, rules=rules)
            assert f.id is not None
            assert parsed.number is not None
            followups.append(
                FollowupTask(
                    key=f"scrape:{f.id}",
                    task_type=TaskType.SCRAPE,
                    payload=ScrapePayload(
                        media_file_id=f.id,
                        number=parsed.number,
                        content_type=parsed.content_type,
                        use_cache=payload.use_cache,
                    ).model_dump(mode="json"),
                )
            )
            scrape += 1

        logger.info(
            "scan completed", path=payload.path, added=added, removed=removed, scrape=scrape, subtitles=subtitles
        )

        return TaskResult(True, result=RefreshResult(added=added, removed=removed, scrape=scrape), followups=followups)

    async def _sync_external_subtitle(self, media: MediaFile, hit: LibraryHit) -> int:
        """按本次遍历所见回写已登记行的外挂字幕标记; 未变化返回 0.

        标记的其它写入点是视频登记与换 path, 二者都不覆盖存量行, 因此库扫描是存量行唯一的补齐途径.
        """
        if media.has_external_subtitle == hit.has_companion_subtitle:
            return 0
        assert media.id is not None
        await self._repo.update_media_file(media.id, has_external_subtitle=hit.has_companion_subtitle)
        return 1
