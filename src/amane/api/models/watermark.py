"""水印样式目录的只读响应模型 (规格 2026-12-01 水印样式目录 §5)."""

from pydantic import BaseModel


class WatermarkStyleItem(BaseModel):
    """一个可选样式: 目录名 + 是否内置 (default 恒 builtin, 其余来自数据目录或插件)."""

    name: str
    builtin: bool


class WatermarkStylesResponse(BaseModel):
    """可选样式清单: default 恒在; 其余为数据目录与插件贡献的并集."""

    styles: list[WatermarkStyleItem]
