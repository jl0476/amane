"""海报裁剪与封面角标. 尺寸判定在本模块; 内容类型策略由 crop.py 的策略矩阵承担."""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Literal

import structlog
from PIL import Image, ImageOps

from ..enums import WatermarkCorner, WatermarkKind
from ..parsing import ContentType, FileInfo, Mosaic, shows_uncensored
from .watermarks import DEFAULT_STYLE, StyleStampBuilder, load_stamp

logger = structlog.get_logger()


class StampOutcome(StrEnum):
    """叠印结果三态: 叠上 / 无章可叠 / 叠印失败.

    ``NO_STAMP`` 是合法空结果 (该相位无对应章图), ``FAILED`` 是异常 (预览端点据此 422).
    """

    STAMPED = "stamped"
    NO_STAMP = "no_stamp"
    FAILED = "failed"


# 标准 DVD 封面约 800x538, 海报为右侧约 379x538 (≈0.704); 默认取 0.7.
_DEFAULT_POSTER_RATIO = 0.7
_DEFAULT_JPEG_QUALITY = 95

# 与自动右侧比 `right:…` 共存于 op=crop.
CROP_BOX_ARGS_PREFIX = "box:"
# 派生键中附加的变换: 顺时针旋转.
_CROP_ROTATION_TOKEN = "r"

_EXIF_ORIENTATION_TAG = 0x0112
# EXIF 方向 5-8 是转置类变换, 宽高互换.
_SWAPPED_ORIENTATIONS = frozenset((5, 6, 7, 8))
# 顺时针角度 → Pillow 的逆时针转置.
_TRANSPOSE_BY_ROTATION: dict[int, Image.Transpose] = {
    90: Image.Transpose.ROTATE_270,
    180: Image.Transpose.ROTATE_180,
    270: Image.Transpose.ROTATE_90,
}

# 裁切前施加的顺时针旋转, 仅 90° 整数倍: 走像素矩阵转置, 不重采样.
CropRotation = Literal[0, 90, 180, 270]


def _save_jpeg(img: Image.Image, path: Path, quality: int) -> None:
    """落盘为 JPEG, 格式由本函数决定而非路径后缀.

    带 alpha 的源图不能直接存 JPEG: Pillow 按 ``.jpg`` 后缀选中 JPEG 编码器后拒绝
    RGBA. 源图是下载来的, 调用方无法预判它是否为 RGBA, 故转码不交给调用方.
    """
    img.convert("RGB").save(path, format="JPEG", quality=quality)


def reencode_jpeg(path: Path, *, quality: int) -> str | None:
    """原地重编码为 JPEG (水印预览的无章输出与可读性预检共用), 编码与 ``_save_jpeg`` 一致.

    源不可解码返回原因字符串 (预览端点据此 422), 成功返回 None. ``convert`` 先行完整
    解码, 重编码不会读到被自身覆写中的文件.
    """
    try:
        with Image.open(path) as img:
            img.convert("RGB").save(path, format="JPEG", quality=quality)
    except Exception as e:
        return str(e)
    return None


def format_crop_box_args(left: int, top: int, right: int, bottom: int, *, rotation: CropRotation = 0) -> str:
    """派生键: 像素框 + 非 0 的旋转, 否则换角度会命中同一结果."""
    args = f"{CROP_BOX_ARGS_PREFIX}{left},{top},{right},{bottom}"
    if rotation:
        args += f":{_CROP_ROTATION_TOKEN}{rotation}"
    return args


def rotated_size(size: tuple[int, int], rotation: CropRotation) -> tuple[int, int]:
    """90° / 270° 旋转后的尺寸: 宽高互换."""
    return (size[1], size[0]) if rotation in (90, 270) else size


def _read_orientation(img: Image.Image) -> int:
    """EXIF 方向标记; 缺失 / 非法按 1 (正常) 处理, 不因坏 EXIF 拒绝整张图."""
    try:
        value = img.getexif().get(_EXIF_ORIENTATION_TAG)
    except Exception as e:
        logger.debug("read exif orientation failed", error=str(e))
        return 1
    return value if isinstance(value, int) and 1 <= value <= 8 else 1


def probe_oriented_size(path: Path) -> tuple[int, int] | None:
    """EXIF 转正后的像素尺寸. 损坏 / 非图像返回 None."""
    try:
        with Image.open(path) as img:
            orientation = _read_orientation(img)
            width, height = img.size
    except Exception as e:
        logger.debug("probe_oriented_size failed", path=str(path), error=str(e))
        return None
    if orientation in _SWAPPED_ORIENTATIONS:
        return (height, width)
    return (width, height)


def _apply_rotation(img: Image.Image, rotation: CropRotation) -> Image.Image:
    method = _TRANSPOSE_BY_ROTATION.get(rotation)
    return img.transpose(method) if method is not None else img


def validate_crop_box(box: tuple[int, int, int, int], image_size: tuple[int, int]) -> bool:
    left, top, right, bottom = box
    w, h = image_size
    if w <= 0 or h <= 0:
        return False
    return left >= 0 and top >= 0 and right <= w and bottom <= h and left < right and top < bottom


def probe_size(path: Path) -> tuple[int, int] | None:
    # 损坏 / 非图像返回 None, 不抛异常.
    try:
        with Image.open(path) as img:
            return img.size
    except Exception as e:
        logger.debug("probe_size failed", path=str(path), error=str(e))
        return None


def should_crop_poster(
    thumb_size: tuple[int, int] | None, candidate_size: tuple[int, int] | None, *, skip_ratio: float
) -> bool:
    """只依据尺寸与阈值判定. 无 thumb 尺寸则 False. 无 poster 候选则 True.

    候选已足够高 (b/h ≥ skip_ratio) 则不裁剪: 裁剪有错位风险.
    """
    if thumb_size is None:
        return False
    if candidate_size is None:
        return True
    h = thumb_size[1]
    b = candidate_size[1]
    if h <= 0 or b <= 0:
        return False
    return (b / h) < skip_ratio


def needs_upscale(
    size: tuple[int, int] | None,
    file_bytes: int,
    *,
    max_dim_threshold: int,
    max_bytes_threshold: int,
) -> bool:
    """最长边 < max_dim_threshold 且 文件大小 ≤ max_bytes_threshold. 无法读取尺寸时不超分."""
    if size is None:
        return False
    if file_bytes > max_bytes_threshold:
        return False
    return max(size) < max_dim_threshold


def crop_poster(
    thumb_path: Path,
    poster_path: Path,
    *,
    poster_ratio: float,
    jpeg_quality: int,
) -> bool:
    """海报取封面右侧, 宽度 = height × poster_ratio."""
    try:
        img = Image.open(thumb_path)
        w, h = img.size

        target_w = int(h * poster_ratio)
        if target_w >= w:
            # 已足够窄, 整图作为海报.
            _save_jpeg(img, poster_path, jpeg_quality)
            return True

        # 从右侧裁剪.
        left = w - target_w
        cropped = img.crop((left, 0, w, h))
        poster_path.parent.mkdir(parents=True, exist_ok=True)
        _save_jpeg(cropped, poster_path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("poster crop failed", path=str(thumb_path), error=str(e))
        return False


def crop_box(
    src_path: Path,
    dest_path: Path,
    box: tuple[int, int, int, int],
    *,
    rotation: CropRotation = 0,
    jpeg_quality: int,
) -> bool:
    """先按 EXIF 转正、再顺时针旋转, 最后裁切; 框相对旋转后的图像 (见 ``validate_crop_box``)."""
    try:
        with Image.open(src_path) as src:
            orientation = _read_orientation(src)
            img = ImageOps.exif_transpose(src) if orientation != 1 else src
            img = _apply_rotation(img, rotation)
            if not validate_crop_box(box, img.size):
                logger.warning(
                    "crop box invalid",
                    path=str(src_path),
                    box=box,
                    rotation=rotation,
                    size=img.size,
                )
                return False
            cropped = img.crop(box)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            _save_jpeg(cropped, dest_path, jpeg_quality)
        return True
    except Exception as e:
        logger.warning("box crop failed", path=str(src_path), error=str(e))
        return False


# 按图高缩放, 海报与封面同高时一样大.
_DEFAULT_SCALE = 0.08
_SCALE_MIN = 0.03
_SCALE_MAX = 0.25
_STAMP_MIN_HEIGHT = 16

_FIXED_KINDS: frozenset[str] = frozenset(
    (WatermarkKind.SUBTITLE, WatermarkKind.UNCENSORED, WatermarkKind.CRACKED, WatermarkKind.LEAKED)
)
_RIGHT_CORNERS = frozenset((WatermarkCorner.TOP_RIGHT, WatermarkCorner.BOTTOM_RIGHT))
_BOTTOM_CORNERS = frozenset((WatermarkCorner.BOTTOM_LEFT, WatermarkCorner.BOTTOM_RIGHT))

# 布局模式: stack 同角向内叠 (现状); clockwise 按相位顺序顺时针轮转四角.
WatermarkLayout = Literal["stack", "clockwise"]

# clockwise 的角位轮转序: 顺时针一圈, 起始角由 start 平移.
_CLOCKWISE_WHEEL: tuple[WatermarkCorner, ...] = (
    WatermarkCorner.TOP_LEFT,
    WatermarkCorner.TOP_RIGHT,
    WatermarkCorner.BOTTOM_RIGHT,
    WatermarkCorner.BOTTOM_LEFT,
)


def _stamp_stems(
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
) -> list[str]:
    """相位 → PNG 主干, 顺序: 中字 / 无码 / 破解 / 流出 / 分辨率."""
    stems: list[str] = []
    if has_subtitle:
        stems.append("subtitle")
    if uncensored:
        stems.append("uncensored")
    if mosaic is Mosaic.CRACKED:
        stems.append("cracked")
    elif mosaic is Mosaic.LEAKED:
        stems.append("leaked")
    if definition:
        stems.append(definition.casefold())
    return stems


def _stamp_kind(stem: str) -> WatermarkKind:
    if stem in _FIXED_KINDS:
        return WatermarkKind(stem)
    return WatermarkKind.DEFINITION


def _corner_for(stem: str, corners: Mapping[WatermarkKind, WatermarkCorner] | None) -> WatermarkCorner:
    kind = _stamp_kind(stem)
    if corners is None:
        return WatermarkCorner.TOP_LEFT
    return corners.get(kind, WatermarkCorner.TOP_LEFT)


def _clockwise_corners(requested: Sequence[WatermarkCorner], start: int) -> list[WatermarkCorner]:
    """AUTO 相位按相位序顺时针轮转取角 (起始 start); 显式角位钉死不轮转但占据其角位.

    轮转指针只在 AUTO 相位上前进, 扫描时跳过已占角位 (防止后继相位落到同一角);
    无空位时 (如四角全被显式钉死) 回退到 start 起始角, 同角多枚由调用方分组后向内叠.
    """
    origin = start % len(_CLOCKWISE_WHEEL)
    assigned: list[WatermarkCorner] = []
    occupied: set[WatermarkCorner] = set()
    pointer = origin
    for corner in requested:
        if corner is not WatermarkCorner.AUTO:
            assigned.append(corner)
            occupied.add(corner)
            continue
        chosen: WatermarkCorner | None = None
        for step in range(len(_CLOCKWISE_WHEEL)):
            index = (pointer + step) % len(_CLOCKWISE_WHEEL)
            candidate = _CLOCKWISE_WHEEL[index]
            if candidate not in occupied:
                chosen = candidate
                pointer = (index + 1) % len(_CLOCKWISE_WHEEL)
                break
        if chosen is None:
            chosen = _CLOCKWISE_WHEEL[origin]
        assigned.append(chosen)
        occupied.add(chosen)
    return assigned


def _fit_stamp(stamp: Image.Image, target_h: int) -> Image.Image | None:
    """裁掉透明边再按高度缩放. 无可见像素则跳过."""
    rgba = stamp.convert("RGBA")
    bbox = rgba.getbbox()
    if bbox is None:
        return None
    cropped = rgba.crop(bbox)
    width, height = cropped.size
    if height <= 0 or width <= 0:
        return None
    new_h = target_h
    new_w = max(1, round(width * new_h / height))
    return cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)


def _paste_stamps(
    img: Image.Image,
    stamps_by_corner: dict[WatermarkCorner, list[Image.Image]],
    *,
    pad: int,
    gap: int,
    offset_x: int = 0,
    offset_y: int = 0,
) -> None:
    """同角按列表顺序向内叠: 上角往下, 下角往上; 右角右对齐. offset 在 pad 落点上向内叠加."""
    width, height = img.size
    pad_x = pad + offset_x
    pad_y = pad + offset_y
    for corner, stamps in stamps_by_corner.items():
        if not stamps:
            continue
        right = corner in _RIGHT_CORNERS
        if corner in _BOTTOM_CORNERS:
            y = height - pad_y
            for stamp in stamps:
                stamp_w, stamp_h = stamp.size
                y -= stamp_h
                x = width - pad_x - stamp_w if right else pad_x
                img.paste(stamp, (x, y), stamp)
                y -= gap
        else:
            y = pad_y
            for stamp in stamps:
                stamp_w, stamp_h = stamp.size
                x = width - pad_x - stamp_w if right else pad_x
                img.paste(stamp, (x, y), stamp)
                y += stamp_h + gap


def apply_cover_watermarks(
    path: Path,
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
    data_dir: Path | None = None,
    custom_folder: Path | None = None,
    style: str = DEFAULT_STYLE,
    resolution_style: str = DEFAULT_STYLE,
    scale: float = _DEFAULT_SCALE,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
    kinds: Mapping[WatermarkKind, bool] | None = None,
    layout: WatermarkLayout = "stack",
    offset_x: int = 0,
    offset_y: int = 0,
    gap: int | None = None,
    start: int = 0,
    style_builder: StyleStampBuilder | None = None,
) -> bool:
    """叠到库路径封面/海报. 无标记或无图则不动. 不修改 Resource 原图.

    只报「是否叠上」, 不区分无章可叠与叠印失败 —— 整理期逐张叠印按张成败记录, 不需要区分;
    需要区分的调用方 (预览端点) 用 :func:`stamp_cover` 的三态结果.
    """
    return (
        stamp_cover(
            path,
            has_subtitle=has_subtitle,
            uncensored=uncensored,
            mosaic=mosaic,
            definition=definition,
            jpeg_quality=jpeg_quality,
            data_dir=data_dir,
            custom_folder=custom_folder,
            style=style,
            scale=scale,
            corners=corners,
            kinds=kinds,
            layout=layout,
            offset_x=offset_x,
            offset_y=offset_y,
            gap=gap,
            start=start,
            style_builder=style_builder,
        )
        is StampOutcome.STAMPED
    )


def stamp_cover(
    path: Path,
    *,
    has_subtitle: bool,
    uncensored: bool,
    mosaic: Mosaic | None,
    definition: str | None,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
    data_dir: Path | None = None,
    custom_folder: Path | None = None,
    style: str = DEFAULT_STYLE,
    resolution_style: str = DEFAULT_STYLE,
    scale: float = _DEFAULT_SCALE,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
    kinds: Mapping[WatermarkKind, bool] | None = None,
    layout: WatermarkLayout = "stack",
    offset_x: int = 0,
    offset_y: int = 0,
    gap: int | None = None,
    start: int = 0,
    style_builder: StyleStampBuilder | None = None,
) -> StampOutcome:
    """叠印三态结果: 叠上 / 无章可叠 / 叠印失败.

    失败与「无章可叠」都曾归入 ``False``: 预览端点据此把「叠印异常」当成「合法空预览」,
    源图仍可读就返回一张无水印图, 而失败本该 422. 二者必须分开.

    章图按 media/watermarks::load_stamp 的查找链解析: ``custom_folder`` 非 None 时完全替代
    其余各级; ``style`` ≠ default 走样式子目录 (插件样式在其后逐 stem 查询 ``style_builder``
    解析出的供图源), default 走旧位置.
    两个路径来源由调用方从生效配置解析: ``data_dir`` 是应用数据目录根, ``custom_folder`` /
    ``style`` 取自 WatermarkConfig, ``style_builder`` 是宿主注入的插件样式解析回调.
    """
    stems = _stamp_stems(has_subtitle=has_subtitle, uncensored=uncensored, mosaic=mosaic, definition=definition)
    stems = [stem for stem in stems if kinds is None or kinds.get(_stamp_kind(stem), True)]
    if not stems:
        return StampOutcome.NO_STAMP
    try:
        with Image.open(path) as src:
            img = src.convert("RGBA")
        width, height = img.size
        if width <= 0 or height <= 0:
            return StampOutcome.NO_STAMP
        ratio = min(_SCALE_MAX, max(_SCALE_MIN, scale))
        target_h = max(_STAMP_MIN_HEIGHT, round(height * ratio))
        pad = max(4, target_h // 8)
        paste_gap = max(4, target_h // 10) if gap is None else gap
        loaded: list[tuple[str, Image.Image]] = []
        for stem in stems:
            # 分辨率相位走 resolution_style (规格 2026-12-01 §4): 与基本水印样式位独立.
            style_for_stem = style if _stamp_kind(stem) is not WatermarkKind.DEFINITION else resolution_style
            raw = load_stamp(stem, data_dir, custom_folder, style_for_stem, style_builder=style_builder)
            if raw is None:
                continue
            fitted = _fit_stamp(raw, target_h)
            if fitted is None:
                continue
            loaded.append((stem, fitted))
        if not loaded:
            return StampOutcome.NO_STAMP
        # AUTO 不是可粘贴角位: 分组前按布局解析为具体角 (stack 下 = TOP_LEFT).
        requested = [_corner_for(stem, corners) for stem, _ in loaded]
        if layout == "clockwise":
            assigned = _clockwise_corners(requested, start)
        else:
            assigned = [WatermarkCorner.TOP_LEFT if corner is WatermarkCorner.AUTO else corner for corner in requested]
        grouped: dict[WatermarkCorner, list[Image.Image]] = {
            corner: [] for corner in WatermarkCorner if corner is not WatermarkCorner.AUTO
        }
        for corner, (_, stamp) in zip(assigned, loaded, strict=True):
            grouped[corner].append(stamp)
        _paste_stamps(img, grouped, pad=pad, gap=paste_gap, offset_x=offset_x, offset_y=offset_y)
        _save_jpeg(img, path, jpeg_quality)
        return StampOutcome.STAMPED
    except Exception as e:
        logger.warning("cover watermark failed", path=str(path), error=str(e))
        return StampOutcome.FAILED


def apply_cover_watermarks_from_info(
    path: Path,
    info: FileInfo,
    content_type: ContentType,
    *,
    jpeg_quality: int = _DEFAULT_JPEG_QUALITY,
    data_dir: Path | None = None,
    custom_folder: Path | None = None,
    style: str = DEFAULT_STYLE,
    resolution_style: str = DEFAULT_STYLE,
    scale: float = _DEFAULT_SCALE,
    corners: Mapping[WatermarkKind, WatermarkCorner] | None = None,
    kinds: Mapping[WatermarkKind, bool] | None = None,
    layout: WatermarkLayout = "stack",
    offset_x: int = 0,
    offset_y: int = 0,
    gap: int | None = None,
    start: int = 0,
    style_builder: StyleStampBuilder | None = None,
) -> bool:
    """``content_type`` 是条目类型: 无码章与列表角标同用 ``parsing/file_info.py::shows_uncensored`` 的口径."""
    return apply_cover_watermarks(
        path,
        has_subtitle=info.has_subtitle,
        uncensored=shows_uncensored(info.mosaic, content_type),
        mosaic=info.mosaic,
        definition=info.definition,
        jpeg_quality=jpeg_quality,
        data_dir=data_dir,
        custom_folder=custom_folder,
        style=style,
        resolution_style=resolution_style,
        scale=scale,
        corners=corners,
        kinds=kinds,
        layout=layout,
        offset_x=offset_x,
        offset_y=offset_y,
        gap=gap,
        start=start,
        style_builder=style_builder,
    )
