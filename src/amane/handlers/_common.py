from __future__ import annotations

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from ..db import Library, MediaFileStatus
from ..library import LibraryHit, LibraryScan, has_companion_subtitle, has_subtitle_in_dir
from ..library.rules import is_in_trash
from ..utils.oshash import compute_oshash
from ..utils.threads import existing_disk_path, in_thread

if TYPE_CHECKING:
    from ..db.models import MediaFile
    from ..db.repository import Repository


class LibraryTaskLocks:
    """同库 ORGANIZE 与 DELETE 共用, 执行期串行."""

    def __init__(self) -> None:
        self._locks: dict[int, asyncio.Lock] = {}
        self._guard = asyncio.Lock()

    async def get(self, library_id: int) -> asyncio.Lock:
        async with self._guard:
            lock = self._locks.get(library_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[library_id] = lock
            return lock


def _walk_files(directory: Path, *, recursive: bool, scan: LibraryScan) -> Iterator[Path]:
    """遍历 ``directory`` 下的文件入口; 排除目录与回收目录整棵子树跳过, 不下钻.

    ``Path.glob`` 无剪枝参数, 被排除的子树仍会被枚举; 手写下钻让排除目录在遍历层
    就不产生 I/O. ``recursive`` 关闭时只取直接子项. 符号链接目录不跟随 (与既有
    「断链视为文件入口」的口径一致, 目录链接按入口文件处理).
    """
    exclude = scan.is_excluded
    stack: list[Path] = [directory]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                if recursive and not is_in_trash(path) and not exclude(path):
                    stack.append(path)
                continue
            # 常规文件或符号链接 (含断链) 视为文件入口; fifo / socket / 设备文件不产出
            # (后续 SCRAPE 的 oshash 打开 fifo 会阻塞).
            if entry.is_file(follow_symlinks=False) or entry.is_symlink():
                yield path


@in_thread
def scan_library(scan_dir: Path, *, recursive: bool, scan: LibraryScan) -> list[LibraryHit]:
    """目录本身、回收目录与排除目录不产出."""
    hits: list[LibraryHit] = []
    for file_path in _walk_files(scan_dir, recursive=recursive, scan=scan):
        kind = scan.classify(file_path)
        if kind is None:
            continue
        hits.append(LibraryHit(file_path, kind))
    return hits


async def register_media_file(
    repo: Repository, library_id: int, path: Path, *, library: Library | None = None
) -> MediaFile:
    """注册不读文件内容; oshash 留给刮削按需计算. 有库配置时立刻查一次同目录字幕."""
    media = await repo.create_media_file(library_id=library_id, path=str(path))
    if library is not None:
        await refresh_external_subtitle(repo, media, library)
    return media


async def refresh_external_subtitle(
    repo: Repository, media: MediaFile, library: Library, *, consume_path: Path | None = None
) -> None:
    """按视频当前所在目录检查一次外挂字幕, 写回 ``MediaFile.has_external_subtitle``.

    库 ``subtitle_extensions`` 为空表示关闭发现, 此时写入假值, 早先命中的角标随之熄灭.
    ``consume_path`` 给定时 (字幕写入目录与视频目录不同, 如链接侧目录), 视频目录未命中再查它所在目录.
    """
    extensions = library.subtitle_extensions or []
    found = await has_companion_subtitle(Path(media.path), extensions)
    if not found and consume_path is not None:
        found = await has_subtitle_in_dir(consume_path.parent, extensions)
    if media.id is None:
        return
    media.has_external_subtitle = found
    await repo.update_media_file(media.id, has_external_subtitle=found)


async def ensure_oshash(repo: Repository, media: MediaFile) -> str | None:
    """已有指纹直接返回; 计算失败留 None, 不阻断刮削."""
    if media.oshash is not None:
        return media.oshash
    disk = await existing_disk_path(Path(media.path))
    if disk is None:
        return None
    media_hash = await compute_oshash(disk)
    if media_hash is None or media.id is None:
        return None
    updated = await repo.update_media_file(media.id, oshash=media_hash)
    return updated.oshash if updated is not None else media_hash


async def finalize_media_file(repo: Repository, media_file_id: int | None, metadata_id: int | None) -> None:
    """media_file_id 为 None 时静默跳过."""
    if media_file_id is None:
        return
    await repo.update_media_file(media_file_id, status=MediaFileStatus.SCRAPED, metadata_id=metadata_id)
