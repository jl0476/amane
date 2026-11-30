"""演员名映射的调和 (规格 docs/superpowers/specs/2026-11-30-actor-name-mapping-design.md §5).

每组 (一名多形等价) 里名字命中**恰好一个**既有 Actor 时, 该组生效: 展示名经
``rename_link_facet`` 归一为 zh_cn —— 别名交换与链接行的 ``metadata.actors``
回写都是它的内建语义. 无命中跳过 (目录不预注册); 名字命中多个既有实体时
同样跳过并记歧义 —— 自动合并可能销毁用户刻意分开的实体 (facet 合并是删除性
操作), 与读侧「歧义保持原文」同口径; 想合并的用户走演员治理手动做.

两条防止把人并错的约束 (实测踩过的坑):

- **同一实体被多个组命中**: 这几个组说的是不同的人 (库里已有泛化实体时会撞上),
  逐个改名会让展示名在几个名字间来回飘移, 每次同步都改一遍. 只认展示名与
  实体当前名一致的那个, 其余按歧义跳过.
- **别名不得挂在别的实体名下**: 别名表按名字反查实体, 把组 A 的展示名挂到
  实体 B 上等于宣称两人同属一人, 下一轮组 A 就会命中 B, 把人并进来. 名字
  已被别的实体占用时跳过该别名.
"""

from dataclasses import dataclass

from sqlmodel import select

from ..actors.mapping import MappingGroup
from ..db.models import Actor, ActorAlias, Metadata, MetadataActor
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
    skipped_multi_group: int = 0
    """同一实体被多个组命中而跳过的组数 (这几个组说的是不同的人)."""
    aliases_skipped: int = 0
    """因该名字已属于别的实体而未挂上的别名数."""
    skipped_name_conflict: int = 0
    """展示名已被别的实体占用而跳过的组数 (两个人同名, 不自动合并)."""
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


async def _name_owned_by_other(session, name: str, actor_id: int) -> bool:
    """该名字是否已是别的实体的展示名或别名. 只读.

    命中别的实体时不能挂到本实体上: 别名表按名字反查实体, 挂上去等于宣称
    两个名字同属一人, 下轮同步据此把另一个人并进来.
    """
    exact = (await session.exec(select(Actor.id).where(Actor.name == name))).first()
    if exact is not None and int(exact) != actor_id:
        return True
    rows = (await session.exec(select(ActorAlias.actor_id).where(ActorAlias.name == name))).all()
    return any(int(row) != actor_id for row in rows)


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
    # 同一实体被多个组命中: 这些组说的是不同的人, 只认展示名与该实体当前名
    # 一致的那个 (即已经归一过的), 其余按歧义跳过 —— 逐个改名会让展示名在几个
    # 名字间来回飘移, 且每次同步都改一遍.
    hits_by_actor: dict[int, list[MappingGroup]] = {}
    for group in groups:
        names = _names_of(group)
        hits = await _hit_actors(session, names)
        if not hits:
            skipped_no_hit += 1
        elif len(hits) > 1:
            skipped_ambiguous += 1
        else:
            hits_by_actor.setdefault(next(iter(hits)), []).append(group)

    for actor_id, actor_groups in hits_by_actor.items():
        if len(actor_groups) == 1:
            plans.append((actor_id, actor_groups[0]))
            continue
        target = await session.get(Actor, actor_id)
        current = target.name if target is not None else None
        same = [g for g in actor_groups if g.zh_cn == current]
        if len(same) == 1:
            plans.append((actor_id, same[0]))
            # 其余组说的是别的人, 本实体不归它们
            skipped_ambiguous += len(actor_groups) - 1
            stats.skipped_multi_group += len(actor_groups) - 1
        else:
            skipped_ambiguous += len(actor_groups)
            stats.skipped_multi_group += len(actor_groups)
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
                # 展示名已被别的实体占用: 改名会撞唯一索引 (``rename_link_facet``
                # 抛 ValueError). 那是两个人同名, 不自动合并 —— 整组跳过.
                if await _name_owned_by_other(session, display, actor_id):
                    stats.skipped_name_conflict += 1
                    continue
                await rename_link_facet(session, spec, actor_id, display)
                stats.actors_renamed += 1
            known = set((await session.exec(select(ActorAlias.name).where(ActorAlias.actor_id == actor_id))).all())
            for name in _names_of(group):
                if name == display or name in known:
                    continue
                # 别名不得挂在别的实体名下 —— 那样别的组会因此命中本实体,
                # 把不同的人并进来. 展示名本身尤其危险: 组 A 的展示名被当成
                # 组 B 的别名后, B 就命中了 A 的人.
                if await _name_owned_by_other(session, name, actor_id):
                    stats.aliases_skipped += 1
                    continue
                session.add(ActorAlias(actor_id=actor_id, name=name))
                known.add(name)
                stats.aliases_added += 1
        await session.commit()
    return stats


async def build_display_name_map(session) -> dict[str, str]:
    """别名 → 展示名唯一映射: 歧义别名 (挂在多个实体) 不收录; 展示名自身不收录 (恒等无意义).

    名字同时是别的实体的展示名时也不收录 —— 那两个实体指的是不同的人, 把
    一个的名字当成另一个的别名会把人并错.
    """
    name_owners: dict[str, set[int]] = {}
    display_names: dict[str, int] = {}
    for actor in (await session.exec(select(Actor))).all():
        if actor.id is None:
            continue
        display_names[actor.name] = actor.id
        for row in (
            await session.exec(select(ActorAlias.name).where(ActorAlias.actor_id == actor.id))
        ).all():
            name_owners.setdefault(row, set()).add(actor.id)
    out: dict[str, str] = {}
    for name, ids in name_owners.items():
        if len(ids) != 1:
            continue
        actor_id = next(iter(ids))
        if display_names.get(name, actor_id) != actor_id:
            continue
        actor = await session.get(Actor, actor_id)
        if actor is not None and actor.name != name:
            out[name] = actor.name
    return out


async def backfill_metadata_actors(session, name_map: dict[str, str]) -> int:
    """存量回填: 真值列与投影表对不上时按投影表改正真值列. 返回改写行数.

    投影表 (``metadata_actors``) 是「这个名字属于哪个人」的权威记录; 真值列
    (``metadata.actors``) 是它的文本镜像. 改名走 ``rename_link_facet`` 时两者
    一并改, 但历史遗留 (手工改库、旧版本) 可能让两者脱节 —— 这里按投影表校正.

    不按别名表反查名字: 别名可能是别人的展示名, 反查会把人并错.
    """
    rows = (await session.exec(select(Metadata.id, Metadata.actors))).all()
    updated = 0
    for meta_id, actors in rows:
        if not actors:
            continue
        links = (
            await session.exec(
                select(Actor.name)
                .join(MetadataActor, MetadataActor.actor_id == Actor.id)
                .where(MetadataActor.metadata_id == meta_id)
                .order_by(MetadataActor.position)
            )
        ).all()
        seen: list[str] = []
        for link in links:
            if link not in seen:
                seen.append(link)
        if seen == actors:
            continue
        meta = await session.get(Metadata, meta_id)
        if meta is not None:
            meta.actors = seen
            session.add(meta)
            updated += 1
    await session.commit()
    return updated
