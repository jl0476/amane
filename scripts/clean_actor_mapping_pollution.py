#!/usr/bin/env python3
"""清理演员名映射旧版调和留下的污染: 实体挂上了别人的别名.

旧版调和把组 A 的展示名挂到了实体 B 的别名表上 —— 别名表按名字反查实体,
挂上去等于宣称两个名字同属一人. 几轮同步后, 一个实体的别名里混进了几十个
不同的人的展示名, 下一轮同步又把这些人并进同一个实体.

判据与动作:
- **污染实体**: 该实体的展示名 + 别名集合命中多个映射组 (组 = 一名多形等价).
  命中多组说明它同时被几组认领.
- **可自动修复**: 展示名本身恰好命中一个组 —— 该组就是它真正属于的人.
  只保留属于该组的别名, 其余 (别人挂上来的) 删掉; 删完即解耦, 下一轮同步
  会把各组归回各自的实体.
- **不自动处理**: 展示名命中 0 个或多个组 —— 那是同名异人或简繁两写, 归谁
  都不对, 留给人工治理 (演员页的合并 / 改名入口).

不动的: ``metadata`` 真值列与 ``metadata_actors`` 投影行 —— 关联行指向哪个
实体是事实, 改名不改归属; 删掉的别名只是不再让下一个组误命中它.

用法:
    python scripts/clean_actor_mapping_pollution.py --data-dir <数据目录> [--dry-run]

需要先停服 (脚本直接改库), 跑完再起.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlmodel import col, select

from amane.actors.mapping import MappingGroup, parse_mapping_xml
from amane.db.engine import create_async_engine_from_path
from amane.db.models import Actor, ActorAlias
from amane.db.repository import Repository


@dataclass
class ActorReport:
    """单个实体的清理结果."""

    actor_id: int
    display_name: str
    keep_group: str
    kept: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    skipped_reason: str = ""


def _norm(name: str) -> str:
    return name.strip().casefold()


def _group_index(groups: list[MappingGroup]) -> dict[str, set[int]]:
    """归一后的名字 → 命中它的组序号集合."""
    index: dict[str, set[int]] = {}
    for i, group in enumerate(groups):
        for name in (group.zh_cn, group.zh_tw, group.jp, *group.aliases):
            if name:
                index.setdefault(_norm(name), set()).add(i)
    return index


async def _load_groups(source_paths: list[Path]) -> list[MappingGroup]:
    """读映射源并合并; 源的分组与解析口径见 actors/mapping.py."""
    from amane.actors.mapping import MAPPING_SOURCES, merge_mapping_sources

    parsed: dict[str, list[MappingGroup]] = {}
    for source, path in zip(MAPPING_SOURCES, source_paths, strict=False):
        if not path.exists():
            raise SystemExit(f"映射源不存在: {path}")
        groups, _ = parse_mapping_xml(path.read_text(encoding="utf-8"), source)
        parsed[source] = groups
    merged = parsed[MAPPING_SOURCES[0]]
    for source in MAPPING_SOURCES[1:]:
        merged, _ = merge_mapping_sources(merged, parsed[source], secondary_source=source)
    return merged


async def plan(repo: Repository, groups: list[MappingGroup]) -> tuple[list[ActorReport], list[ActorReport]]:
    """算出每个实体的清理动作; 返回 (可修复, 不自动处理)."""
    index = _group_index(groups)
    async with repo._session() as session:
        actors = (await session.exec(select(Actor))).all()
        alias_rows = (await session.exec(select(ActorAlias))).all()
    by_actor: dict[int, list[str]] = {}
    for row in alias_rows:
        by_actor.setdefault(int(row.actor_id), []).append(row.name)

    fixable: list[ActorReport] = []
    manual: list[ActorReport] = []
    for actor in actors:
        if actor.id is None:
            continue
        owned = {actor.name, *by_actor.get(actor.id, [])}
        hit: set[int] = set()
        for name in owned:
            hit |= index.get(_norm(name), set())
        if len(hit) <= 1:
            continue
        own_groups = index.get(_norm(actor.name), set())
        if len(own_groups) != 1:
            manual.append(
                ActorReport(
                    actor_id=actor.id,
                    display_name=actor.name,
                    keep_group="",
                    skipped_reason=f"展示名命中 {len(own_groups)} 个组 (同名异人或简繁两写), 需人工判定",
                )
            )
            continue
        keep_group_id = next(iter(own_groups))
        keep: list[str] = []
        drop: list[str] = []
        for name in by_actor.get(actor.id, []):
            if keep_group_id in index.get(_norm(name), set()):
                keep.append(name)
            else:
                drop.append(name)
        fixable.append(
            ActorReport(
                actor_id=actor.id,
                display_name=actor.name,
                keep_group=groups[keep_group_id].zh_cn,
                kept=keep,
                dropped=drop,
            )
        )
    return fixable, manual


async def apply(repo: Repository, reports: list[ActorReport]) -> int:
    """删除外来别名行; 返回删除行数."""
    removed = 0
    async with repo._session() as session:
        for report in reports:
            if not report.dropped:
                continue
            rows = (
                await session.exec(
                    select(ActorAlias).where(
                        col(ActorAlias.actor_id) == report.actor_id,
                        col(ActorAlias.name).in_(report.dropped),
                    )
                )
            ).all()
            for row in rows:
                await session.delete(row)
                removed += 1
        await session.commit()
    return removed


async def main() -> int:
    parser = argparse.ArgumentParser(description="清理演员名映射旧版调和留下的别名污染")
    parser.add_argument("--data-dir", required=True, type=Path, help="数据目录 (含 amane.db)")
    parser.add_argument("--jam", type=Path, help="jam 源 XML 路径")
    parser.add_argument("--mdc", type=Path, help="mdc 源 XML 路径")
    parser.add_argument("--dry-run", action="store_true", help="只输出计划, 不改库")
    args = parser.parse_args()

    db_path = args.data_dir / "amane.db"
    if not db_path.exists():
        raise SystemExit(f"找不到库: {db_path}")
    sources = [p for p in (args.jam, args.mdc) if p is not None]
    if not sources:
        raise SystemExit("需要 --jam / --mdc 指向映射源 XML")

    groups = await _load_groups(sources)
    engine = await create_async_engine_from_path(db_path)
    repo = Repository(engine)
    try:
        fixable, manual = await plan(repo, groups)
        print(f"映射组 {len(groups)} 个")  # noqa: T201
        print(f"可自动修复实体 {len(fixable)} 个, 需人工处理 {len(manual)} 个")  # noqa: T201
        total_drop = sum(len(r.dropped) for r in fixable)
        print(f"待删别名行 {total_drop} 条")  # noqa: T201
        for report in manual:
            print(f"  [人工] {report.actor_id} {report.display_name}: {report.skipped_reason}")  # noqa: T201
        if args.dry_run:
            print("--dry-run: 不改库")  # noqa: T201
            for report in fixable[:20]:
                print(
                    f"  {report.actor_id} {report.display_name} -> 组 {report.keep_group!r}, 删 {len(report.dropped)} 条"
                )  # noqa: T201
            return 0
        removed = await apply(repo, fixable)
        print(f"已删别名行 {removed} 条")  # noqa: T201
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
