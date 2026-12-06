"""上游缺图占位图的识别: 重定向终址与内容指纹两道判据.

终址判据看路径, 只能覆盖上游已固定的几条路径; 内容指纹看像素, 上游换路径或直出 200 仍能拦住.
指纹取 8×8 灰度网格, 与 JPEG 重压缩、缩放无关 (同图重编码后逐格差 ≤ 1), 不同占位图模板之间
差 29 以上, 与真实海报差 100 以上。判定阈值因此有大幅余量.

模板只收实际观测到的上游缺图图样; 新增模板须先确认它与真实海报的距离远大于阈值.
"""

from base64 import b64decode
from pathlib import Path

import structlog
from PIL import Image

logger = structlog.get_logger()

GRID_SIZE = 8
"""指纹网格边长: 64 个灰度格足够区分占位图与真实图, 又对重编码 / 缩放不敏感."""

_MAX_GRID_DELTA = 6
"""单格判定阈值. 同图重编码 / 缩放的逐格差 ≤ 1, 不同模板间 ≥ 29, 取 6 留足余量."""

_TEMPLATES: dict[str, str] = {
    "dmm_now_printing": ("+/Hw7/Dx8fzz2uPp4tvc9/Td7vb06d/49eLw9PTx4/n36O7x8O7p+vnx6dvb5/L7++Pf3uDf5v3++/r7/Pr6/w=="),
    "dmm_no_image": "7Ozt7u7t7Ozu8PP09PPw7vL3+Pn5+Pby8+zx7+7u7PT09PPn6PT09PL2+Pj3+Pby7vHz9fXz8e7s7O7v7u7s7A==",
}
"""已知占位图模板: ``dmm_now_printing`` 是 90×122 / 590×800 / 295×400 三个尺寸共用的同一张灰图,
``dmm_no_image`` 是 mono 系 147×200 的 NO IMAGE 图. 值为 8×8 灰度网格的 base64."""


def _grid(img: Image.Image) -> bytes:
    return img.convert("L").resize((GRID_SIZE, GRID_SIZE), Image.Resampling.LANCZOS).tobytes()


def fingerprint(path: Path) -> bytes | None:
    """盘上图片的指纹; 读不出或不是图片时返回 None."""
    try:
        with Image.open(path) as img:
            return _grid(img)
    except Exception as e:
        logger.debug("placeholder fingerprint failed", path=str(path), error=str(e))
        return None


def _distance(a: bytes, b: bytes) -> int:
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def matches_known_placeholder(fp: bytes) -> str | None:
    """与任一模板足够接近时返回模板名; 否则返回 None."""
    for name, encoded in _TEMPLATES.items():
        if _distance(fp, b64decode(encoded)) <= _MAX_GRID_DELTA:
            return name
    return None


def is_placeholder_image(path: Path) -> str | None:
    """盘上文件是已知占位图时返回模板名; 读不出 / 不是图片 / 不像占位图时返回 None."""
    fp = fingerprint(path)
    if fp is None:
        return None
    return matches_known_placeholder(fp)
