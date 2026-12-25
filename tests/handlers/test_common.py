"""tests for amane.handlers._common -- handler 间共享单元."""

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from amane.db import MediaFileStatus
from amane.handlers._common import (
    ensure_oshash,
    finalize_media_file,
    refresh_external_subtitle,
    register_media_file,
    scan_library,
)
from amane.library import LibraryFileKind, LibraryHit, LibraryScan

if TYPE_CHECKING:
    from amane.db.repository import Repository


def _names(hits: list[LibraryHit], kind: LibraryFileKind) -> set[str]:
    return {h.path.name for h in hits if h.kind is kind}


class TestScanLibrary:
    """扫库遍历 + 分类."""

    @pytest.fixture
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "a.mp4").touch()
        (tmp_path / "b.txt").touch()
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "c.mkv").touch()
        (sub / "d.nfo").touch()
        deep = sub / "deep"
        deep.mkdir()
        (deep / "e.avi").touch()
        return tmp_path

    def test_recursive_media(self, tree: Path):
        hits = scan_library.sync(tree, recursive=True, scan=LibraryScan())
        assert _names(hits, LibraryFileKind.MEDIA) == {"a.mp4", "c.mkv", "e.avi"}
        assert _names(hits, LibraryFileKind.SKIP) == set()
        assert _names(hits, LibraryFileKind.UNWANTED) == set()

    def test_non_recursive_top_level(self, tree: Path):
        hits = scan_library.sync(tree, recursive=False, scan=LibraryScan())
        assert _names(hits, LibraryFileKind.MEDIA) == {"a.mp4"}

    def test_patterns_and_blacklist(self, tree: Path):
        (tree / "广告.html").touch()
        (tree / "trailer.mp4").touch()
        hits = scan_library.sync(
            tree,
            recursive=True,
            scan=LibraryScan(patterns=["*.txt", "*.nfo"], trailer_pattern="(?i)trailer", blacklist_patterns=["广告"]),
        )
        assert _names(hits, LibraryFileKind.MEDIA) == {"b.txt", "d.nfo"}
        assert _names(hits, LibraryFileKind.SKIP) == {"trailer.mp4"}
        assert _names(hits, LibraryFileKind.UNWANTED) == {"广告.html"}

    def test_empty_dir(self, tmp_path: Path):
        assert scan_library.sync(tmp_path, recursive=True, scan=LibraryScan()) == []

    def test_directories_and_trash_omitted(self, tree: Path):
        (tree / "fake.mp4").mkdir()
        trash = tree / ".amane_trash"
        trash.mkdir()
        (trash / "ad.mp4").touch()
        hits = scan_library.sync(tree, recursive=True, scan=LibraryScan())
        assert all(h.path.is_file() for h in hits)
        assert {h.path.name for h in hits} == {"a.mp4", "c.mkv", "e.avi"}

    def test_min_file_size(self, tree: Path):
        (tree / "a.mp4").write_bytes(b"x" * 10)
        (tree / "sub" / "c.mkv").write_bytes(b"x" * 100)
        (tree / "sub" / "deep" / "e.avi").write_bytes(b"x" * 100)
        hits = scan_library.sync(tree, recursive=True, scan=LibraryScan(min_file_size=50))
        assert _names(hits, LibraryFileKind.MEDIA) == {"c.mkv", "e.avi"}
        assert _names(hits, LibraryFileKind.UNWANTED) == {"a.mp4"}

    @pytest.mark.asyncio
    async def test_in_thread_matches_sync(self, tree: Path):
        scan = LibraryScan()
        assert await scan_library(tree, recursive=True, scan=scan) == scan_library.sync(tree, recursive=True, scan=scan)


class TestEnsureOshash:
    """按需计算指纹; 已有值不重算, 失败留 None."""

    @pytest.mark.asyncio
    async def test_computes_and_persists(self, repo: Repository, tmp_path):
        video = tmp_path / "MIDV-123.mkv"
        video.write_bytes(bytes(range(256)) * (65536 * 2 // 256))
        media = await repo.create_media_file(library_id=1, path=str(video))
        assert media.id is not None
        assert await ensure_oshash(repo, media) == "a0601fdf9f610000"
        stored = await repo.get_media_file(media.id)
        assert stored is not None
        assert stored.oshash == "a0601fdf9f610000"

    @pytest.mark.asyncio
    async def test_reuses_existing(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/nope.mp4")
        assert media.id is not None
        await repo.update_media_file(media.id, oshash="already")
        media = await repo.get_media_file(media.id)
        assert media is not None
        assert await ensure_oshash(repo, media) == "already"

    @pytest.mark.asyncio
    async def test_tiny_file_stays_none(self, repo: Repository, tmp_path):
        video = tmp_path / "MIDV-123.mp4"
        video.write_bytes(b"tiny")
        media = await repo.create_media_file(library_id=1, path=str(video))
        assert media.id is not None
        assert await ensure_oshash(repo, media) is None
        stored = await repo.get_media_file(media.id)
        assert stored is not None
        assert stored.oshash is None


class TestFinalizeMediaFile:
    """标记 MediaFile 已刮削并关联 Metadata."""

    @pytest.mark.asyncio
    async def test_updates_status_and_metadata(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/m/ABC-123.mp4")
        assert media.id is not None
        await finalize_media_file(repo, media.id, metadata_id=42)

        updated = await repo.get_media_file(media.id)
        assert updated is not None
        assert updated.status == MediaFileStatus.SCRAPED
        assert updated.metadata_id == 42

    @pytest.mark.asyncio
    async def test_none_media_file_id_is_noop(self, repo: Repository):
        # 不应抛异常
        await finalize_media_file(repo, None, metadata_id=42)

    @pytest.mark.asyncio
    async def test_none_metadata_id_still_marks_scraped(self, repo: Repository):
        media = await repo.create_media_file(library_id=1, path="/m/ABC-456.mp4")
        assert media.id is not None
        await finalize_media_file(repo, media.id, metadata_id=None)

        updated = await repo.get_media_file(media.id)
        assert updated is not None
        assert updated.status == MediaFileStatus.SCRAPED


class TestExternalSubtitle:
    """登记与改 path 时的同目录字幕检查."""

    @pytest.mark.asyncio
    async def test_register_media_file_reads_library_extensions(self, repo: Repository, tmp_path: Path):
        (tmp_path / "MIDV-001.mp4").touch()
        (tmp_path / "MIDV-001.chs.srt").touch()
        library = await repo.create_library(name="t", path=str(tmp_path), subtitle_extensions=[".srt"])
        assert library.id is not None

        media = await register_media_file(repo, library.id, tmp_path / "MIDV-001.mp4", library=library)
        assert media.has_subtitle is True
        assert media.has_external_subtitle is True
        assert media.has_subtitle_in_name is False
        assert media.id is not None
        stored = await repo.get_media_file(media.id)
        assert stored is not None
        assert stored.has_external_subtitle is True

    @pytest.mark.asyncio
    async def test_register_media_file_without_library_leaves_flag(self, repo: Repository, tmp_path: Path):
        (tmp_path / "MIDV-002.mp4").touch()
        (tmp_path / "MIDV-002.srt").touch()

        media = await register_media_file(repo, 1, tmp_path / "MIDV-002.mp4")
        assert media.has_external_subtitle is False

    @pytest.mark.asyncio
    async def test_refresh_clears_stale_flag(self, repo: Repository, tmp_path: Path):
        video = tmp_path / "MIDV-003.mp4"
        video.touch()
        subtitle = tmp_path / "MIDV-003.srt"
        subtitle.touch()
        library = await repo.create_library(name="t", path=str(tmp_path), subtitle_extensions=[".srt"])
        assert library.id is not None

        media = await register_media_file(repo, library.id, video, library=library)
        assert media.id is not None
        assert media.has_external_subtitle is True

        await refresh_external_subtitle(repo, media, library)
        assert media.has_external_subtitle is True

        subtitle.unlink()
        await refresh_external_subtitle(repo, media, library)
        assert media.has_external_subtitle is False
        stored = await repo.get_media_file(media.id)
        assert stored is not None
        assert stored.has_subtitle is False

    @pytest.mark.asyncio
    async def test_refresh_without_path_change_keeps_name_marker(self, repo: Repository, tmp_path: Path):
        video = tmp_path / "MIDV-004-C.mp4"
        video.touch()
        library = await repo.create_library(name="t", path=str(tmp_path), subtitle_extensions=[])
        assert library.id is not None

        media = await register_media_file(repo, library.id, video, library=library)
        assert media.has_subtitle_in_name is True
        assert media.has_external_subtitle is False
        assert media.has_subtitle is True

    @pytest.mark.asyncio
    async def test_refresh_falls_back_to_consume_dir(self, repo: Repository, tmp_path: Path):
        """视频目录无字幕时回查写入目录 (链接侧): 命中写回 True."""
        video_dir, link_dir = tmp_path / "video", tmp_path / "links"
        video_dir.mkdir()
        link_dir.mkdir()
        (video_dir / "ABC-123.mp4").touch()
        (link_dir / "ABC-123.srt").touch()
        library = await repo.create_library(name="t", path=str(tmp_path), subtitle_extensions=[".srt"])
        assert library.id is not None
        media = await repo.create_media_file(library_id=library.id, path=str(video_dir / "ABC-123.mp4"))
        assert media.id is not None

        await refresh_external_subtitle(repo, media, library, consume_path=link_dir / "ABC-123.srt")

        assert media.has_external_subtitle is True
        stored = await repo.get_media_file(media.id)
        assert stored is not None
        assert stored.has_external_subtitle is True

    @pytest.mark.asyncio
    async def test_refresh_without_consume_path_only_checks_video_dir(self, repo: Repository, tmp_path: Path):
        """默认 ``consume_path=None`` 只查视频目录: 字幕仅在写入目录时保持 False."""
        video_dir, link_dir = tmp_path / "video", tmp_path / "links"
        video_dir.mkdir()
        link_dir.mkdir()
        (video_dir / "ABC-123.mp4").touch()
        (link_dir / "ABC-123.srt").touch()
        library = await repo.create_library(name="t", path=str(tmp_path), subtitle_extensions=[".srt"])
        assert library.id is not None
        media = await repo.create_media_file(library_id=library.id, path=str(video_dir / "ABC-123.mp4"))
        assert media.id is not None

        await refresh_external_subtitle(repo, media, library)

        assert media.has_external_subtitle is False
        stored = await repo.get_media_file(media.id)
        assert stored is not None
        assert stored.has_external_subtitle is False

    @pytest.mark.asyncio
    async def test_refresh_stale_consume_path_with_video_dir_hit_is_true(self, repo: Repository, tmp_path: Path):
        """链接侧路径陈旧 (不存在) 但视频目录有字幕: 视频目录命中即 True."""
        video_dir, link_dir = tmp_path / "video", tmp_path / "links"
        video_dir.mkdir()
        link_dir.mkdir()
        (video_dir / "ABC-123.mp4").touch()
        (video_dir / "ABC-123.srt").touch()
        library = await repo.create_library(name="t", path=str(tmp_path), subtitle_extensions=[".srt"])
        assert library.id is not None
        media = await repo.create_media_file(library_id=library.id, path=str(video_dir / "ABC-123.mp4"))
        assert media.id is not None

        await refresh_external_subtitle(repo, media, library, consume_path=link_dir / "gone.srt")

        assert media.has_external_subtitle is True


class TestScanLibraryExcludeDirs:
    """排除目录在遍历入口剪枝: 整棵子树不产出任何命中, 也不下钻."""

    @pytest.fixture
    def tree(self, tmp_path: Path) -> Path:
        (tmp_path / "a.mp4").touch()
        out = tmp_path / "sorted"
        out.mkdir()
        (out / "b.mp4").touch()
        nested = out / "NUM"
        nested.mkdir()
        (nested / "c.mkv").touch()
        (out / "poster.jpg").touch()
        (tmp_path / "keep.mp4").touch()
        return tmp_path

    def test_excluded_subtree_omitted(self, tree: Path):
        scan = LibraryScan(exclude_dirs=["sorted"], exclude_root=tree)
        hits = scan_library.sync(tree, recursive=True, scan=scan)
        assert _names(hits, LibraryFileKind.MEDIA) == {"a.mp4", "keep.mp4"}

    def test_excluded_absolute_path(self, tree: Path):
        scan = LibraryScan(exclude_dirs=[str(tree / "sorted")])
        hits = scan_library.sync(tree, recursive=True, scan=scan)
        assert _names(hits, LibraryFileKind.MEDIA) == {"a.mp4", "keep.mp4"}

    def test_excluded_dir_self_not_a_hit(self, tree: Path):
        """排除目录自身即便含视频也不产出命中, 与未排除目录 (目录不产出) 行为一致."""
        scan = LibraryScan(exclude_dirs=[str(tree / "sorted")])
        hits = scan_library.sync(tree, recursive=False, scan=scan)
        assert _names(hits, LibraryFileKind.MEDIA) == {"a.mp4", "keep.mp4"}

    def test_no_exclude_scans_everything(self, tree: Path):
        hits = scan_library.sync(tree, recursive=True, scan=LibraryScan())
        assert _names(hits, LibraryFileKind.MEDIA) == {"a.mp4", "b.mp4", "c.mkv", "keep.mp4"}

    def test_library_scan_is_excluded_files_and_dirs(self, tmp_path: Path):
        scan = LibraryScan(exclude_dirs=["sorted", "/abs/out"], exclude_root=tmp_path)
        assert scan.is_excluded(tmp_path / "sorted" / "NUM" / "A.mp4") is True
        assert scan.is_excluded(tmp_path / "sorted") is True
        assert scan.is_excluded(tmp_path / "sorted" / "poster.jpg") is True
        assert scan.is_excluded(tmp_path / "other" / "A.mp4") is False
        assert scan.is_excluded(Path("/abs/out/x.mp4")) is True
        assert scan.is_excluded(Path("/abs/out2/x.mp4")) is False


class TestScanLibraryFileEntryKinds:
    """文件入口口径: 符号链接 (含断链) 入选, fifo 等非常规文件不产出."""

    def test_symlink_and_broken_symlink_are_entries(self, tmp_path: Path):
        target = tmp_path / "real.mp4"
        target.write_bytes(b"x")
        (tmp_path / "link.mp4").symlink_to(target)
        (tmp_path / "broken.mp4").symlink_to(tmp_path / "nonexistent.mp4")
        hits = scan_library.sync(tmp_path, recursive=True, scan=LibraryScan())
        assert _names(hits, LibraryFileKind.MEDIA) == {"real.mp4", "link.mp4", "broken.mp4"}

    def test_fifo_not_an_entry(self, tmp_path: Path):
        os.mkfifo(tmp_path / "pipe.mp4")
        hits = scan_library.sync(tmp_path, recursive=True, scan=LibraryScan())
        assert hits == []
