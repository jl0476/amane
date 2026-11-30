"""封面角标 PNG 查找链: custom_folder → 样式目录 → 插件样式 → 旧位置 → 内置包.

文件名与 FileInfo 相位对齐 (全小写): subtitle / uncensored / cracked / leaked,
以及分辨率 `definition.casefold()` (内置覆盖 DEFINITION_VALUES 的每一档).
档位名先归一, 旧名 (`sd` / `hd`) 仍可作 stem 或文件名: 用户目录整层优先, 层内先规范名再别名,
因此只替换了 `sd.png` 的用户不会被内置的 `480p.png` 抢先生效.
缺文件则跳过该枚, 不回退文字. 有码 / VR / 3D 无对应相位, 不内置.

查找链 (custom_folder 非 None 时完全替代 — 其余各级不参与):
1. `{custom_folder}/{stem}.png`
2. `{data_dir_root}/watermarks/{style}/{stem}.png`  仅 style != "default"
3. 插件样式  style 命中已启用插件贡献的样式名时逐 stem 查询 provider (设计 §4.4;
   样式名集合来自发现期声明的 style_names, "default" 为内置保留名不可能命中)
4. `{data_dir_root}/watermarks/{stem}.png`          仅 style == "default" (旧位置, 兼容存量)
5. 内置包 (仅 default 一套)
用户文件损坏记 warning 回退下一级; 目录缺失等同无文件; 插件缺 stem / 供图损坏 / 解析回调
异常同样记 warning 回退下一级.
"""

from collections.abc import Callable
from importlib.resources import files
from io import BytesIO
from pathlib import Path
from typing import Protocol

import structlog
from PIL import Image

from ...enums import BUILTIN_WATERMARK_STYLE

logger = structlog.get_logger()

USER_DIRNAME = "watermarks"
DEFAULT_STYLE = BUILTIN_WATERMARK_STYLE


_STEM_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def is_stamp_stem(stem: str) -> bool:
    return bool(stem) and all(ch in _STEM_CHARS for ch in stem)


class StyleStampSource(Protocol):
    """插件样式供图面: 与 ``amane.plugin`` 的 ``WatermarkStyleProvider`` 结构同形.

    ``stamp`` 返回 PNG 字节; ``None`` = 该 stem 本样式不提供 (回退下一级).
    """

    def stamp(self, style: str, stem: str) -> bytes | None: ...


type StyleStampBuilder = Callable[[str], StyleStampSource | None]
"""样式解析回调: 样式名 → 供图源; ``None`` = 该样式无插件提供 (未注册或插件未启用).

由调用层注入 (宿主侧按插件注册表构建), media 层不接触插件管理器 — 与 ``media/crop.py``
的 ``DetectorBuilder`` 同构.
"""


def load_stamp(
    stem: str,
    data_dir_root: Path | None = None,
    custom_folder: Path | None = None,
    style: str = DEFAULT_STYLE,
    *,
    style_builder: StyleStampBuilder | None = None,
) -> Image.Image | None:
    """按查找链取章图; 都没有则 None."""
    if not is_stamp_stem(stem):
        return None
    name = f"{stem}.png"
    if custom_folder is not None:
        # 第 1 级: 完全替代 — 缺失/损坏都只回退内置, 不落回 data_dir 系各级.
        loaded = _open_user(custom_folder / name)
        return loaded if loaded is not None else _load_builtin(name)
    if data_dir_root is not None:
        # 第 2 / 4 级互斥: 样式子目录仅 style != default 参与 (旧位置不兜底), 旧位置仅 default 参与.
        user_root = data_dir_root / USER_DIRNAME
        path = user_root / style / name if style != DEFAULT_STYLE else user_root / name
        loaded = _open_user(path)
        if loaded is not None:
            return loaded
    if style_builder is not None:
        # 第 3 级: 插件样式 — 解析回调在用户目录未命中后才调用 (供图源按样式名解析, 无逐 stem 开销).
        source = _resolve_style(style_builder, style)
        if source is not None:
            loaded = _open_plugin(source, style, stem)
            if loaded is not None:
                return loaded
    return _load_builtin(name)  # 第 5 级


def _resolve_style(builder: StyleStampBuilder, style: str) -> StyleStampSource | None:
    """样式解析回调的异常兜底: 注册表侧故障不中断查找链, 记 warning 后该级跳过."""
    try:
        return builder(style)
    except Exception as e:
        logger.warning("watermark style resolve failed, falling back", style=style, error=str(e))
        return None


def _open_plugin(source: StyleStampSource, style: str, stem: str) -> Image.Image | None:
    """插件供图级: PNG 字节解码为 RGBA. ``None`` = 不提供 / 调用异常 / 字节损坏 (回退下一级)."""
    try:
        png = source.stamp(style, stem)
    except Exception as e:
        logger.warning("plugin watermark failed, falling back", style=style, stem=stem, error=str(e))
        return None
    if png is None:
        return None
    try:
        with Image.open(BytesIO(png)) as img:
            return img.convert("RGBA")
    except Exception as e:
        logger.warning("plugin watermark unreadable, falling back", style=style, stem=stem, error=str(e))
        return None


def _open_user(path: Path) -> Image.Image | None:
    """用户级章图: 不存在返回 None (该级跳过); 损坏记 warning 由调用方回退下一级."""
    if not path.is_file():
        return None
    loaded = _open_rgba(path)
    if loaded is None:
        logger.warning("user watermark unreadable, falling back", path=str(path))
    return loaded


def _load_builtin(name: str) -> Image.Image | None:
    ref = files(__name__).joinpath(name)
    if not ref.is_file():
        return None
    try:
        with ref.open("rb") as fh, Image.open(fh) as img:
            return img.convert("RGBA")
    except Exception as e:
        logger.warning("builtin watermark unreadable", name=name, error=str(e))
        return None


def _open_rgba(path: Path) -> Image.Image | None:
    try:
        with Image.open(path) as img:
            return img.convert("RGBA")
    except Exception as e:
        logger.warning("watermark open failed", path=str(path), error=str(e))
        return None
