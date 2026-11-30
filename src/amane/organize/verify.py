"""整理产物的落盘验证: 单条目自检与库级巡检共用同一套判定.

只读, 只 stat + 读文件头, 不做像素解码 —— 巡检要在网盘挂载上跑, 逐图解码太贵.
判定口径: 存在 / 非 0 字节 / 图片按文件头可识别 / NFO 可解析且引用的图片在盘.
"""

from enum import StrEnum
from pathlib import Path
from xml.etree import ElementTree

from pydantic import BaseModel

from ..media.file_type import sniff_file

VERIFY_ISSUE_LIMIT = 500
"""巡检结果的条数上限; 超出只累加 total, 不写进清单 (口径同 ORGANIZE_CONFLICT_LIMIT)."""

_NFO_REF_TAGS = ("poster", "cover", "fanart")


class VerifyIssueKind(StrEnum):
    MISSING = "missing"
    """预期产物在盘上不存在."""
    EMPTY = "empty"
    """产物存在但 0 字节."""
    NOT_IMAGE = "not_image"
    """图片产物文件头不可识别 (非 JPEG/PNG 等已登记格式)."""
    NFO_UNPARSEABLE = "nfo_unparseable"
    """NFO 存在但不是可解析的 XML (根元素应为 movie)."""
    NFO_REF_MISSING = "nfo_ref_missing"
    """NFO 图片元素引用的文件与 NFO 不同目录缺失."""
    ORPHAN_DIR = "orphan_dir"
    """目录里只有图片没有视频, 且不是任何已登记条目的落盘目录 (挂载层失败遗留)."""
    DB_PATH_MISSING = "db_path_missing"
    """media_files 登记的路径在盘上不存在."""


class VerifyIssue(BaseModel):
    kind: VerifyIssueKind
    path: str
    detail: str = ""
    """补充说明: 缺失的是哪张图、NFO 哪个元素引用了它等; 空串表示无补充."""


def verify_artifacts(artifacts: list[tuple[str, Path]]) -> list[VerifyIssue]:
    """逐个核对「本轮预期落盘」的产物; 返回问题清单, 全健康为空.

    ``artifacts`` 是 (种类名, 路径) 列表, 只应包含整理流程**确实写过**的产物
    (nfo / 视频 / 本轮复制的图片) —— 刮削侧本来就没图不算整理缺陷, 不在此列.
    图片按文件头识别 (sniff_file), NFO 顺带核对图片元素引用与自身同目录的文件.
    """
    issues: list[VerifyIssue] = []
    for kind, path in artifacts:
        problem = _check_file(path)
        if problem is not None:
            issues.append(VerifyIssue(kind=VerifyIssueKind(problem), path=str(path), detail=kind))
            continue
        if path.suffix.lower() == ".nfo":
            issues.extend(_check_nfo_refs(path))
    return issues


def _check_file(path: Path) -> str | None:
    """单个产物文件的存在 / 空 / 类型判定; None = 健康."""
    try:
        stat = path.stat()
    except OSError:
        return VerifyIssueKind.MISSING.value
    if stat.st_size == 0:
        return VerifyIssueKind.EMPTY.value
    if path.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and sniff_file(path) is None:
        return VerifyIssueKind.NOT_IMAGE.value
    return None


def _check_nfo_refs(nfo_path: Path) -> list[VerifyIssue]:
    """NFO 图片元素引用的文件按 NFO 同目录解析; 引用缺失逐条报告."""
    try:
        root = ElementTree.fromstring(nfo_path.read_text(encoding="utf-8"))
    except OSError, ElementTree.ParseError:
        return [VerifyIssue(kind=VerifyIssueKind.NFO_UNPARSEABLE, path=str(nfo_path))]
    issues: list[VerifyIssue] = []
    for tag in _NFO_REF_TAGS:
        ref = root.findtext(tag)
        if not ref:
            continue
        target = nfo_path.parent / ref
        if not target.is_file():
            issues.append(
                VerifyIssue(
                    kind=VerifyIssueKind.NFO_REF_MISSING,
                    path=str(target),
                    detail=tag,
                )
            )
    return issues


def scan_library_dirs(
    root: Path,
    *,
    placed_dirs: set[str],
    registered_paths: set[str],
) -> tuple[list[VerifyIssue], int]:
    """遍历库根下每个含图片的目录, 核对四件套与孤儿目录; 返回 (问题清单, 扫过的目录数).

    ``placed_dirs`` 是该库已登记条目的落盘目录集合 (由调用方从 media_files 聚合),
    ``registered_paths`` 是全部登记路径集合 (核对 DB 路径在盘). 只读; 问题超
    ``VERIFY_ISSUE_LIMIT`` 后停止收集, total 由调用方按返回清单长度计.
    """
    issues: list[VerifyIssue] = []
    scanned = 0
    issues.extend(
        VerifyIssue(kind=VerifyIssueKind.DB_PATH_MISSING, path=path)
        for path in registered_paths
        if not Path(path).exists()
    )
    for d in sorted(root.rglob("*")):
        if not d.is_dir() or d.name.startswith("."):
            continue
        entries = list(d.iterdir())
        if not any(e.is_file() for e in entries):
            continue
        scanned += 1
        videos = [e for e in entries if e.is_file() and e.suffix.lower() in _VIDEO_EXTS]
        images = [e for e in entries if e.is_file() and e.suffix.lower() in _IMAGE_EXTS]
        if not images and not videos:
            continue
        for image in images:
            problem = _check_file(image)
            if problem is not None:
                issues.append(VerifyIssue(kind=VerifyIssueKind(problem), path=str(image)))
        nfo = next((e for e in entries if e.is_file() and e.suffix.lower() == ".nfo"), None)
        if nfo is not None:
            issues.extend(_check_nfo_refs(nfo))
        if not videos and str(d) not in placed_dirs and images:
            issues.append(
                VerifyIssue(
                    kind=VerifyIssueKind.ORPHAN_DIR,
                    path=str(d),
                    detail=f"{len(images)} images",
                )
            )
        if len(issues) >= VERIFY_ISSUE_LIMIT:
            break
    return issues, scanned


def verify_task_dirs(
    dirs: list[str],
    registered_paths: set[str],
) -> tuple[list[VerifyIssue], int]:
    """按整理任务动过的目录做定向巡检: 四件套 / NFO 引用 / 登记路径在盘.

    目录集合来自任务结果的 ``organized_dirs``, 都是已登记条目的落盘目录,
    因此没有孤儿判定; ``registered_paths`` 取这些目录下的登记路径,
    缺失同样报 ``db_path_missing``. 返回 (问题清单, 扫过的目录数).
    """
    issues: list[VerifyIssue] = []
    scanned = 0
    for dir_str in dirs:
        d = Path(dir_str)
        if not d.is_dir():
            issues.append(VerifyIssue(kind=VerifyIssueKind.ORPHAN_DIR, path=dir_str, detail="目录已不在盘"))
            continue
        scanned += 1
        entries = list(d.iterdir())
        videos = [e for e in entries if e.is_file() and e.suffix.lower() in _VIDEO_EXTS]
        if not videos:
            issues.append(VerifyIssue(kind=VerifyIssueKind.MISSING, path=dir_str, detail="视频"))
        for image in entries:
            if image.is_file() and image.suffix.lower() in _IMAGE_EXTS:
                problem = _check_file(image)
                if problem is not None:
                    issues.append(VerifyIssue(kind=VerifyIssueKind(problem), path=str(image)))
        nfo = next((e for e in entries if e.is_file() and e.suffix.lower() == ".nfo"), None)
        if nfo is not None:
            issues.extend(_check_nfo_refs(nfo))
        issues.extend(
            VerifyIssue(kind=VerifyIssueKind.DB_PATH_MISSING, path=path)
            for path in registered_paths
            if Path(path).parent == d and not Path(path).exists()
        )
        if len(issues) >= VERIFY_ISSUE_LIMIT:
            break
    return issues, scanned


_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".m2ts"})
_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
