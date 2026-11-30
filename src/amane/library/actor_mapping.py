"""演员名映射的调和 (规格 docs/superpowers/specs/2026-11-30-actor-name-mapping-design.md §5).

每组 (一名多形等价) 里名字命中**恰好一个**既有 Actor 时, 该组生效: 展示名经
``rename_link_facet`` 归一为 zh_cn —— 别名交换与链接行的 ``metadata.actors``
回写都是它的内建语义. 无命中跳过 (目录不预注册); 名字命中多个既有实体时
同样跳过并记歧义 —— 自动合并可能销毁用户刻意分开的实体 (facet 合并是删除性
操作), 与读侧「歧义保持原文」同口径; 想合并的用户走演员治理手动做.
"""

from dataclasses import dataclass

from sqlmodel import select

from ..actors.mapping import MappingGroup
from ..db.models import Actor, ActorAlias
from ..db.repos.base import acquire_write_lock
from ..db.repos.facet_helpers import LINK_FACETS, FacetKind, rename_link_facet


@dataclass
class ReconcileStats:
    groups: int = 0
    """实际生效的组数 (名字恰命中一个既有实体的)."""
    skipped_no_hit: int = 0
    """无命中的组数 (目录不预注册)."""
    skipped_ambiguous: int = 0
    """名字命中多个既有实体而跳过的组数 (不自动合并)."""
    actors_renamed: int = 0
    aliases_added: int = 0


def _names_of(group: MappingGroup) -> list[str]:
    return [n for n in (group.zh_cn, group.zh_tw, group.jp, *group.aliases) if n]


async def _hit_actors(session, names: list[str]) -> dict[int, set[str]]:
    """名字集合 → {既有 Actor.id: 命中的名字}. 只读."""
    hits: dict[int, set[str]] = {}
    for name in names:
        exact = (await session.exec(select(Actor).where(Actor.name == name))).first()
        if exact is not None and exact.id is not None:
            hits.setdefault(exact.id, set()).add(name)
        alias_rows = (await session.exec(select(ActorAlias.actor_id).where(ActorAlias.name == name))).all()
        for actor_id in alias_rows:
            hits.setdefault(int(actor_id), set()).add(name)
    return hits


async def reconcile_actor_names(
    session,
    groups: list[MappingGroup],
    *,
    batch_size: int = 500,
) -> ReconcileStats:
    """把映射组调和进 Actor/ActorAlias; 会话由调用方提供, 本函数分批提交.

    改名走 facet 治理实现 (``rename_link_facet``, 需写锁并由调用方提交), 语义与
    人工治理一致: 别名交换、链接行的 ``metadata.actors`` 回写. 幂等: 重跑同内容时
    各步均为无动作.
    """
    stats = ReconcileStats()
    spec = LINK_FACETS[FacetKind.ACTOR]

    plans: list[tuple[int, MappingGroup]] = []  # (actor_id, group)
    skipped_no_hit = 0
    skipped_ambiguous = 0
    for group in groups:
        names = _names_of(group)
        hits = await _hit_actors(session, names)
        if not hits:
            skipped_no_hit += 1
        elif len(hits) > 1:
            skipped_ambiguous += 1
        else:
            plans.append((next(iter(hits)), group))
    stats.skipped_no_hit = skipped_no_hit
    stats.skipped_ambiguous = skipped_ambiguous
    stats.groups = len(plans)

    for chunk_start in range(0, len(plans), batch_size):
        await session.commit()  # 结束收集阶段的读事务
        await acquire_write_lock(session)
        for actor_id, group in plans[chunk_start : chunk_start + batch_size]:
            display = group.zh_cn
            target = await session.get(Actor, actor_id)
            if target is None:
                continue
            if target.name != display:
                await rename_link_facet(session, spec, actor_id, display)
                stats.actors_renamed += 1
            known = set((await session.exec(select(ActorAlias.name).where(ActorAlias.actor_id == actor_id))).all())
            for name in _names_of(group):
                if name != display and name not in known:
                    session.add(ActorAlias(actor_id=actor_id, name=name))
                    known.add(name)
                    stats.aliases_added += 1
        await session.commit()
    return stats
