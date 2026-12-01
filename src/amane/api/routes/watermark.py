"""水印样式目录 (规格 2026-12-01 水印样式目录 §5): 只读枚举, 无写接口."""

from pathlib import Path

from fastapi import APIRouter

from ..deps import ConfigDep, RuntimeDep
from ..models.watermark import WatermarkStyleItem, WatermarkStylesResponse


def _dir_styles(data_dir: Path) -> list[WatermarkStyleItem]:
    """数据目录下含 subtitle.png 的一级子目录 → 样式条目 (builtin=False)."""
    root = data_dir / "watermarks"
    if not root.is_dir():
        return []
    return [
        WatermarkStyleItem(name=entry.name, builtin=False)
        for entry in sorted(root.iterdir(), key=lambda p: p.name)
        if entry.is_dir() and (entry / "subtitle.png").is_file()
    ]


def _plugin_styles(runtime) -> list[WatermarkStyleItem]:
    """插件 watermark_style 扩展声明的样式名 (builtin=False); 插件管理器缺位时为空."""
    if runtime.factory is None:
        return []
    return [WatermarkStyleItem(name=name, builtin=False) for name in runtime.factory.watermark_style_names()]


async def _build_styles_response(runtime, data_dir: Path) -> WatermarkStylesResponse:
    """并集去重: 目录样式与插件样式同名视为同一来源, 先到者 (目录) 优先."""
    seen: set[str] = set()
    styles: list[WatermarkStyleItem] = []
    for item in (
        WatermarkStyleItem(name="default", builtin=True),
        *_dir_styles(data_dir),
        *_plugin_styles(runtime),
    ):
        if item.name not in seen:
            seen.add(item.name)
            styles.append(item)
    return WatermarkStylesResponse(styles=styles)


router = APIRouter(prefix="/watermark", tags=["watermark"])


@router.get("/styles", response_model=WatermarkStylesResponse)
async def list_watermark_styles(runtime: RuntimeDep, config: ConfigDep) -> WatermarkStylesResponse:
    """可选水印样式清单: 内置 default 加数据目录样式与插件贡献样式 (规格 2026-12-01 水印样式目录 §5)."""
    return await _build_styles_response(runtime, config.cold.data_dir)
