"""排除目录判定原语: 相对/绝对、祖先命中、归一与边界."""

from pathlib import Path

import pytest

from amane.library.exclude import excluded_keys, is_excluded


@pytest.mark.parametrize(
    ("excludes", "path", "expected"),
    [
        pytest.param(["sorted"], "/lib/sorted/N/A.mp4", True, id="相对项命中子树"),
        pytest.param(["sorted"], "/lib/sorted/A.mp4", True, id="相对项命中目录自身"),
        pytest.param(["sorted"], "/lib/sorted2/A.mp4", False, id="同前缀不同段不命中"),
        pytest.param(["sorted"], "/lib/A.mp4", False, id="库根下不命中"),
        pytest.param(["sorted"], "/other/lib/sorted/A.mp4", False, id="相对项按库根解释"),
        pytest.param(["/abs/sorted"], "/abs/sorted/N/A.mp4", True, id="绝对项命中子树"),
        pytest.param(["/abs/sorted"], "/abs/sorted2/A.mp4", False, id="绝对项同前缀不同段不命中"),
        pytest.param(["/abs/sorted"], "/lib/sorted/A.mp4", False, id="绝对项不命中其它根"),
        pytest.param(["sorted", "/abs/out"], "/abs/out/A.mp4", True, id="多条排除项任一命中"),
        pytest.param(["./sorted/../sorted"], "/lib/sorted/A.mp4", True, id="dot 段归一后命中"),
        pytest.param([], "/lib/sorted/A.mp4", False, id="空排除集一律不命中"),
        pytest.param(["   "], "/lib/sorted/A.mp4", False, id="空白项不命中"),
    ],
)
def test_is_excluded(excludes: list[str], path: str, expected: bool) -> None:
    keys = excluded_keys(excludes, root=Path("/lib"))
    assert is_excluded(path, keys=keys) is expected
