"""目录级排除的判定原语: 扫描遍历与删除执行共用同一套口径.

排除项是库根下的相对路径或绝对路径, 命中判定为「与某项相等或落在某项之下」.
语义必须与删除侧一致, 否则会出现「扫描排除但删除不排除」的分裂 —— 判定原语因此
放在中立层, 由 `handlers/delete.py` 与 `LibraryScan` 共同导入.

本模块不做用户输入归一: 删除侧的路径来自 API 校验过的 payload, 原样判定;
配置侧的归一 (去空白、去重) 由 `normalized_exclude_dirs` 在入库前完成.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePath

from ..utils.path import path_key


def normalized_exclude_dirs(values: Sequence[str]) -> list[str]:
    """配置侧归一: 去空白、剔除空串、保序去重."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        stripped = raw.strip()
        if not stripped or stripped in seen:
            continue
        seen.add(stripped)
        out.append(stripped)
    return out


def excluded_keys(paths: Iterable[str | Path], *, root: Path | None) -> set[str]:
    """排除项归约为比较键集合, 供 `is_excluded` 按分量命中.

    相对路径按 ``root`` 解释; 传入 ``root=None`` 时相对路径按字面处理 (调用方已保证绝对).
    文件路径放进集合无害 —— 文件路径下没有子孙.
    """
    keys: set[str] = set()
    for raw in paths:
        candidate = Path(raw)
        if root is not None and not candidate.is_absolute():
            candidate = root / candidate
        keys.add(path_key(candidate))
    return keys


def is_excluded(path: str | Path, *, keys: set[str]) -> bool:
    """路径自身或任一祖先命中排除集合即真.

    目录传入时覆盖整棵子树; 文件传入时覆盖其父目录链 —— 单文件事件判定与
    目录下钻剪枝共用本判定. 逐级查父目录, 万级规模下仍是有界次数.
    """
    key = PurePath(path_key(path))
    if os.fspath(key) in keys:
        return True
    return any(os.fspath(parent) in keys for parent in key.parents)
