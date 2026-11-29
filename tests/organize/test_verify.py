"""organize/verify 的单元测试: 产物自检判定与库级巡检扫描."""

from pathlib import Path

import pytest

from amane.organize.verify import (
    VERIFY_ISSUE_LIMIT,
    VerifyIssueKind,
    scan_library_dirs,
    verify_artifacts,
)

_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8

_NFO_ALL_REFS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<movie>
  <poster>a-poster.jpg</poster>
  <cover>a-thumb.jpg</cover>
  <fanart>a-fanart.jpg</fanart>
</movie>
"""


def _make_video(d: Path, name: str = "a.mp4") -> Path:
    p = d / name
    p.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 16)
    return p


def _make_image(d: Path, name: str, payload: bytes = _JPEG) -> Path:
    p = d / name
    p.write_bytes(payload)
    return p


def _make_nfo(d: Path, name: str = "a.nfo", text: str = _NFO_ALL_REFS) -> Path:
    p = d / name
    p.write_text(text, encoding="utf-8")
    return p


def test_verify_artifacts_all_healthy(tmp_path: Path) -> None:
    """健康产物集合 (视频 + NFO + 三图 + NFO 引用全在盘) 返回空问题清单."""
    _make_video(tmp_path)
    _make_image(tmp_path, "a-poster.jpg")
    _make_image(tmp_path, "a-thumb.jpg")
    _make_image(tmp_path, "a-fanart.jpg")
    nfo = _make_nfo(tmp_path)

    issues = verify_artifacts(
        [("video", tmp_path / "a.mp4"), ("nfo", nfo), ("image", tmp_path / "a-thumb.jpg")]
    )
    assert issues == []


@pytest.mark.parametrize(
    ("payload", "kind"),
    [
        pytest.param(None, VerifyIssueKind.MISSING, id="missing"),
        pytest.param(b"", VerifyIssueKind.EMPTY, id="empty"),
        pytest.param(b"definitely not an image", VerifyIssueKind.NOT_IMAGE, id="not-image"),
    ],
)
def test_verify_artifacts_image_problems(tmp_path: Path, payload: bytes | None, kind: VerifyIssueKind) -> None:
    """图片产物的三类问题: 缺失 / 0 字节 / 文件头不可识别."""
    path = tmp_path / "a-thumb.jpg"
    if payload is not None:
        path.write_bytes(payload)

    issues = verify_artifacts([("封面", path)])
    assert len(issues) == 1
    assert issues[0].kind is kind
    assert issues[0].path == str(path)
    assert issues[0].detail == "封面"


def test_verify_artifacts_nfo_unparseable(tmp_path: Path) -> None:
    """NFO 不是合法 XML → nfo_unparseable."""
    nfo = tmp_path / "a.nfo"
    nfo.write_text("<movie><poster></", encoding="utf-8")

    issues = verify_artifacts([("nfo", nfo)])
    assert [i.kind for i in issues] == [VerifyIssueKind.NFO_UNPARSEABLE]


def test_verify_artifacts_nfo_ref_missing_reports_each_tag(tmp_path: Path) -> None:
    """NFO 引用的图片缺失 → 逐元素报告, detail 带元素名."""
    _make_nfo(tmp_path)  # 引用 a-poster / a-thumb / a-fanart, 全都不在盘

    issues = verify_artifacts([("nfo", tmp_path / "a.nfo")])
    assert sorted(i.detail for i in issues) == ["cover", "fanart", "poster"]
    assert all(i.kind is VerifyIssueKind.NFO_REF_MISSING for i in issues)


def test_verify_artifacts_nfo_without_refs_healthy(tmp_path: Path) -> None:
    """NFO 无图片元素 (来源全缺时合法) 不产生问题."""
    _make_nfo(tmp_path, text="<?xml version='1.0'?><movie><title>t</title></movie>")

    assert verify_artifacts([("nfo", tmp_path / "a.nfo")]) == []


def test_verify_artifacts_video_suffix_not_image_checked(tmp_path: Path) -> None:
    """视频产物只查存在与非空, 不按图片文件头判 (mp4 头不在图片判定范围)."""
    video = _make_video(tmp_path)

    assert verify_artifacts([("video", video)]) == []


def test_scan_library_dirs_reports_missing_and_orphan(tmp_path: Path) -> None:
    """库级扫描: 健康目录不报; 缺图目录报 missing; 孤儿目录 (有图无视频且非登记目录) 报 orphan."""
    good = tmp_path / "good"
    good.mkdir()
    _make_video(good)
    _make_image(good, "a-thumb.jpg")

    incomplete = tmp_path / "incomplete"
    incomplete.mkdir()
    _make_video(incomplete)
    _make_nfo(incomplete)  # 引用三图全缺
    _make_image(incomplete, "a-poster.jpg")

    orphan = tmp_path / "orphan"
    orphan.mkdir()
    _make_image(orphan, "b-poster.jpg")

    placed = {str(good), str(incomplete)}
    registered = {str(good / "a.mp4"), str(incomplete / "a.mp4")}

    issues, scanned = scan_library_dirs(tmp_path, placed_dirs=placed, registered_paths=registered)
    assert scanned == 3
    kinds = sorted(i.kind for i in issues)
    # incomplete: NFO 引用的 cover / fanart 缺失 (poster 在盘); orphan: 一条孤儿目录
    assert kinds.count(VerifyIssueKind.NFO_REF_MISSING) == 2
    assert kinds.count(VerifyIssueKind.ORPHAN_DIR) == 1
    assert not any(i.kind is VerifyIssueKind.MISSING for i in issues)


def test_scan_library_dirs_registered_path_missing(tmp_path: Path) -> None:
    """DB 登记路径在盘上不存在 → db_path_missing (不依赖目录遍历)."""
    issues, _ = scan_library_dirs(
        tmp_path, placed_dirs=set(), registered_paths={str(tmp_path / "gone.mp4")}
    )
    assert [i.kind for i in issues] == [VerifyIssueKind.DB_PATH_MISSING]


def test_scan_library_dirs_issues_capped(tmp_path: Path) -> None:
    """问题超 VERIFY_ISSUE_LIMIT 停止收集 (清单长度不超过上限)."""
    for index in range(VERIFY_ISSUE_LIMIT + 10):
        d = tmp_path / f"orphan-{index}"
        d.mkdir()
        _make_image(d, "x-poster.jpg")

    issues, scanned = scan_library_dirs(tmp_path, placed_dirs=set(), registered_paths=set())
    assert len(issues) == VERIFY_ISSUE_LIMIT
    assert scanned <= VERIFY_ISSUE_LIMIT + 10


def test_scan_library_dirs_skips_hidden_and_empty(tmp_path: Path) -> None:
    """隐藏目录与空目录跳过."""
    hidden = tmp_path / ".hidden"
    hidden.mkdir()
    _make_image(hidden, "x.jpg")
    (tmp_path / "empty").mkdir()

    issues, scanned = scan_library_dirs(tmp_path, placed_dirs=set(), registered_paths=set())
    assert issues == []
    assert scanned == 0
