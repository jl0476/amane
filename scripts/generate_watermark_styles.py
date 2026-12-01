#!/usr/bin/env python3
"""程序化生成水印样式章图 (规格 2026-12-01 水印样式目录 §3).

每套样式 = 12 张 1000×600 透明 PNG, 与内置章图实物清单逐一对齐:
相位 4 张 (subtitle=中字 / uncensored=无码 / cracked=破解 / leaked=流出)
+ 分辨率 8 张 (480p/720p/1080p/1440p/4k/8k, hd/sd 为旧名别名各生成一份).

字体取 Noto Sans CJK Bold (系统 fontconfig); 产出目录不存在时创建, 已存在的
同名文件覆盖 (脚本幂等). default 样式不生成 —— 内置章即 default.

用法:
    python scripts/generate_watermark_styles.py --data-dir <数据目录> [--styles clean1,clean2,oldred,oldgreen]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

CANVAS = (1000, 600)
"""画布规格与内置章一致; 叠加期 _fit_stamp 裁透明边后按图高缩放, 画布大小不影响成品."""

FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
)

PHASE_TEXTS = {
    "subtitle": "中字",
    "uncensored": "无码",
    "cracked": "破解",
    "leaked": "流出",
}
RESOLUTION_STEMS = ("480p", "720p", "1080p", "1440p", "4k", "8k", "hd", "sd")
RESOLUTION_TEXTS = {
    "480p": "480P",
    "720p": "720P",
    "1080p": "1080P",
    "1440p": "1440P",
    "4k": "4K",
    "8k": "8K",
    "hd": "HD",
    "sd": "SD",
}

#: 样式 → (字色, 底色或 None, 描边色或 None). 底色画圆角矩形; 描边沿文字外廓.
STYLES: dict[str, tuple[str, str | None, str | None]] = {
    "clean1": ("#ffffff", "#1a1a1ae0", None),
    "clean2": ("#ffffff", None, "#1a1a1a"),
    "oldred": ("#ffd700", "#c00000", None),
    "oldgreen": ("#ffffff", "#1b7a3d", None),
}


def _font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    raise SystemExit("未找到 Noto Sans CJK 字体, 请安装 fonts-noto-cjk")


def _rounded(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], radius: int, fill: str) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def _stamp(style: str, text: str, font_size: int = 160) -> Image.Image:
    """单枚章: 文字按样式上色, 底条/描边按样式取舍; 画布随后裁到内容边."""
    color, bg, outline = STYLES[style]
    font = _font(font_size)
    probe = Image.new("RGBA", (10, 10))
    text_w = ImageDraw.Draw(probe).textbbox((0, 0), text, font=font)
    tw, th = int(text_w[2] - text_w[0]), int(text_w[3] - text_w[1])
    pad_x, pad_y = 60, 40
    width, height = tw + pad_x * 2, th + pad_y * 2
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if bg is not None:
        _rounded(draw, (0, 0, width - 1, height - 1), radius=32, fill=bg)
    pos = (pad_x - text_w[0], pad_y - text_w[1])
    if outline is not None:
        # 描边沿文字外廓八方向偏移, 模拟 stroke; 无底条样式的可读性来源.
        for dx in (-6, 0, 6):
            for dy in (-6, 0, 6):
                if dx or dy:
                    draw.text((pos[0] + dx, pos[1] + dy), text, font=font, fill=outline)
    draw.text(pos, text, font=font, fill=color)
    return img.crop(img.getbbox())


def _emit(style: str, out_root: Path, font_size: int) -> int:
    out_dir = out_root / style
    out_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for stem, text in {**PHASE_TEXTS, **RESOLUTION_TEXTS}.items():
        stamp = _stamp(style, text, font_size)
        # 统一画布规格: 内容居中到 1000×600 (叠加期裁透明边, 画布仅作载体).
        canvas = Image.new("RGBA", CANVAS, (0, 0, 0, 0))
        canvas.paste(stamp, ((CANVAS[0] - stamp.width) // 2, (CANVAS[1] - stamp.height) // 2), stamp)
        canvas.save(out_dir / f"{stem}.png")
        count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="生成水印样式章图")
    parser.add_argument("--data-dir", required=True, type=Path, help="数据目录 (watermarks/ 落在其下)")
    parser.add_argument("--styles", default=",".join(STYLES), help="逗号分隔的样式清单 (默认全部)")
    parser.add_argument("--font-size", type=int, default=160, help="章文字字号")
    args = parser.parse_args()

    styles = [s.strip() for s in args.styles.split(",") if s.strip()]
    unknown = [s for s in styles if s not in STYLES]
    if unknown:
        raise SystemExit(f"未知样式: {unknown} (可选: {list(STYLES)})")
    out_root = args.data_dir / "watermarks"
    for style in styles:
        count = _emit(style, out_root, args.font_size)
        print(f"{style}: {count} 张 -> {out_root / style}")  # noqa: T201
    return 0


if __name__ == "__main__":
    sys.exit(main())
