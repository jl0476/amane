"""水印样式目录端点 (规格 §5): default 恒在 + 数据目录样式 + 插件贡献样式, 并集去重."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from httpx2 import AsyncClient

if TYPE_CHECKING:
    from fastapi import FastAPI


def _stamp_dir(data_dir: Path, name: str, *, with_subtitle: bool = True) -> None:
    """布置一个候选样式目录: 含/不含 subtitle.png 决定是否入列."""
    target = data_dir / "watermarks" / name
    target.mkdir(parents=True, exist_ok=True)
    if with_subtitle:
        (target / "subtitle.png").write_bytes(b"png")


async def _styles(client: AsyncClient) -> list[dict[str, Any]]:
    resp = await client.get("watermark/styles")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"styles"}
    return body["styles"]


def _names(styles: list[dict[str, Any]]) -> list[str]:
    return [s["name"] for s in styles]


@pytest.mark.parametrize(
    ("prepare", "factory_names", "expected_names"),
    [
        pytest.param(lambda _: None, None, ["default"], id="无目录无插件仅 default"),
        pytest.param(
            lambda d: _stamp_dir(d, "clean1"),
            None,
            ["default", "clean1"],
            id="含 subtitle.png 的目录入列且 builtin=False",
        ),
        pytest.param(
            lambda d: (_stamp_dir(d, "oldred", with_subtitle=False), _stamp_dir(d, "clean1")),
            None,
            ["default", "clean1"],
            id="缺 subtitle.png 的目录不入列",
        ),
        pytest.param(
            lambda d: (_stamp_dir(d, "zz"), _stamp_dir(d, "aa"), (d / "watermarks" / "loose.png").write_bytes(b"x")),
            None,
            ["default", "aa", "zz"],
            id="多目录按名排序, 散文件不入列",
        ),
        pytest.param(
            lambda _: None, ("plug_a", "plug_b"), ["default", "plug_a", "plug_b"], id="插件样式 builtin=False"
        ),
        pytest.param(
            lambda d: (_stamp_dir(d, "clean1"),),
            ("clean1", "plug_b"),
            ["default", "clean1", "plug_b"],
            id="同名目录与插件样式去重, 目录优先",
        ),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_list_watermark_styles(
    client: AsyncClient,
    app: FastAPI,
    tmp_path: Path,
    prepare: Callable[[Path], None],
    factory_names: tuple[str, ...] | None,
    expected_names: list[str],
) -> None:
    prepare(tmp_path / "data")
    factory = None if factory_names is None else SimpleNamespace(watermark_style_names=lambda: factory_names)
    object.__setattr__(app.state.runtime, "factory", factory)

    styles = await _styles(client)

    assert _names(styles) == expected_names
    for item in styles:
        assert item["builtin"] is (item["name"] == "default")
