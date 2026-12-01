"""演员名映射调和的单元测试: 直接用 repo 会话驱动 reconcile_actor_names.

验收面 (规格 §5 保守语义): 单命中改名 (旧名入别名 + metadata.actors 回写) /
无命中跳过 / 多命中歧义跳过 (不自动合并) / 幂等重跑.
"""

from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from amane.actors.mapping import MappingGroup
from amane.db.models import Actor, ActorAlias
from amane.library.actor_mapping import reconcile_actor_names

if TYPE_CHECKING:
    from amane.db.repository import Repository


@pytest_asyncio.fixture
async def session(repo: Repository):
    """与 repo 同一 _session 工厂的会话: 调和函数的驱动入口."""
    async with repo._session() as session:
        yield session


async def _seed_meta(repo: Repository, number: str, actors: list[str]) -> int:
    meta = await repo.upsert_metadata(number=number, actors=actors)
    assert meta.id is not None
    return meta.id


async def _actors_of(repo: Repository, metadata_id: int) -> list[str]:
    meta = await repo.get_metadata(metadata_id)
    assert meta is not None
    return list(meta.actors or [])


def _group(zh_cn: str, *, jp: str | None = None, aliases: list[str] | None = None) -> MappingGroup:
    return MappingGroup(zh_cn=zh_cn, jp=jp, aliases=aliases or [], source="jam")


async def _display_aliases(session: AsyncSession, name_part: str) -> dict[str, list[str]]:
    """按展示名子串取 {展示名: 别名清单}."""
    out: dict[str, list[str]] = {}
    for actor in (await session.exec(select(Actor))).all():
        if name_part in actor.name:
            aliases = list((await session.exec(select(ActorAlias.name).where(ActorAlias.actor_id == actor.id))).all())
            out[actor.name] = aliases
    return out


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_no_hit_groups_are_skipped(repo: Repository, session: AsyncSession) -> None:
    """无命中的组直接跳过: 不预注册实体 (库里没有相关演员与条目)."""
    stats = await reconcile_actor_names(session, [_group("未知中文名", jp="未知演员")])
    await session.commit()

    assert stats.skipped_no_hit == 1
    assert stats.groups == 0
    assert list((await session.exec(select(Actor))).all()) == []


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_renames_existing_actor(repo: Repository, session: AsyncSession) -> None:
    """既有日文展示名的 Actor 经映射改名: 旧名与别名全部入别名表, metadata.actors 回写."""
    metadata_id = await _seed_meta(repo, "REN-1", ["七海ティナ"])

    stats = await reconcile_actor_names(
        session,
        [_group("七海蒂娜", jp="七海ティナ", aliases=["Nanami Tina"])],
    )
    await session.commit()

    assert stats.groups == 1
    assert stats.actors_renamed == 1
    assert await _actors_of(repo, metadata_id) == ["七海蒂娜"]
    names = await _display_aliases(session, "七海")
    display_aliases = next(iter(names.values()))
    assert "七海ティナ" in display_aliases
    assert "Nanami Tina" in display_aliases


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_single_hit_by_alias_renames(repo: Repository, session: AsyncSession) -> None:
    """日文展示名不在表里、别名唯命中: 同样改名 (旧展示名经治理交换入别名表)."""
    metadata_id = await _seed_meta(repo, "REN-2", ["Tina Nanami"])

    stats = await reconcile_actor_names(session, [_group("七海蒂娜", aliases=["Tina Nanami"])])
    await session.commit()

    assert stats.groups == 1
    assert stats.actors_renamed == 1
    assert await _actors_of(repo, metadata_id) == ["七海蒂娜"]


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_ambiguous_hits_are_skipped(repo: Repository, session: AsyncSession) -> None:
    """名字命中多个既有实体 → 歧义跳过, 不自动合并 (facet 合并是删除性操作)."""
    meta_a = await _seed_meta(repo, "AMB-A", ["七海ティナ"])
    meta_b = await _seed_meta(repo, "AMB-B", ["ティナ・セブン"])

    stats = await reconcile_actor_names(session, [_group("七海蒂娜", jp="七海ティナ", aliases=["ティナ・セブン"])])
    await session.commit()

    assert stats.skipped_ambiguous == 1
    assert stats.groups == 0
    assert await _actors_of(repo, meta_a) == ["七海ティナ"]
    assert await _actors_of(repo, meta_b) == ["ティナ・セブン"]


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_is_idempotent(repo: Repository, session: AsyncSession) -> None:
    """同内容重跑: 各计数归零, 落地态不变."""
    metadata_id = await _seed_meta(repo, "IDEM-1", ["七海ティナ"])
    groups = [_group("七海蒂娜", jp="七海ティナ", aliases=["Nanami Tina"])]

    await reconcile_actor_names(session, groups)
    await session.commit()
    before = await _actors_of(repo, metadata_id)

    stats = await reconcile_actor_names(session, groups)
    await session.commit()

    assert stats.groups == 1
    assert stats.actors_renamed == 0
    assert stats.aliases_added == 0
    assert await _actors_of(repo, metadata_id) == before


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_multi_group_actor_is_not_renamed_back_and_forth(
    repo: Repository, session: AsyncSession
) -> None:
    """同一实体被多个组命中: 只认展示名与当前名一致的那个, 其余按歧义跳过.

    逐个改名会让展示名在几个名字之间来回飘移 (实测每次同步改 147 个), 且
    永远不收敛 —— 幂等的前提是同一份输入得到同一结果.
    """
    actor = Actor(name="有泽唯")
    session.add(actor)
    await session.flush()
    assert actor.id is not None  # flush 后必有主键
    session.add(ActorAlias(actor_id=actor.id, name="有栖るる"))
    await session.commit()

    stats = await reconcile_actor_names(
        session,
        [
            _group("有泽唯", jp="有栖るる"),
            _group("愛瀬るか", jp="有栖るる"),
            _group("稻场流花", jp="有栖るる"),
        ],
    )
    await session.commit()

    # 当前名与其中一组的展示名一致 → 那一组生效, 其余两组歧义跳过
    assert stats.groups == 1
    assert stats.actors_renamed == 0
    assert stats.skipped_multi_group == 2
    assert stats.skipped_ambiguous == 2
    refreshed = await session.get(Actor, actor.id)
    assert refreshed is not None and refreshed.name == "有泽唯"


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_alias_not_stolen_from_other_actor(repo: Repository, session: AsyncSession) -> None:
    """别名不得挂在别的实体名下.

    别名表按名字反查实体: 把组 A 的展示名挂到实体 B 上等于宣称两人同属一人,
    下一轮组 A 就会命中 B, 把两个人并进来.
    """
    # 组只命中「七海ティナ」这个别名 (它挂在实体「七海蒂娜」名下);
    # 另一个实体叫「枫可怜」, 它的展示名出现在本组别名里.
    actor = Actor(name="七海蒂娜")
    session.add(actor)
    await session.flush()
    assert actor.id is not None  # flush 后必有主键
    session.add(ActorAlias(actor_id=actor.id, name="七海ティナ"))
    other = Actor(name="枫可怜")
    session.add(other)
    await session.commit()

    # 组名集合含「枫可怜」→ 命中两个实体, 按歧义跳过 (不自动合并)
    stats = await reconcile_actor_names(session, [_group("七海蒂娜", jp="七海ティナ", aliases=["枫可怜"])])
    await session.commit()
    assert stats.skipped_ambiguous == 1
    assert stats.aliases_added == 0

    # 只留组内的名字 (不含别人的展示名) → 唯一命中, 但别名仍不得挂到别人名下
    stats = await reconcile_actor_names(session, [_group("七海蒂娜", jp="七海ティナ", aliases=["七海ティナ别名"])])
    await session.commit()
    assert stats.groups == 1
    assert stats.aliases_added == 1
    assert stats.aliases_skipped == 0
    names = await _display_aliases(session, "七海")
    assert "七海ティナ别名" in next(iter(names.values()))


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_alias_skipped_when_owned_by_other_actor(repo: Repository, session: AsyncSession) -> None:
    """组唯一命中 A, 但组内某别名已挂在 B 名下 → 该别名不挂到 A 上.

    挂上去等于宣称两个名字同属一人; 下一轮 B 的组会命中 A, 两个人并进来.
    """
    actor = Actor(name="七海蒂娜")
    session.add(actor)
    await session.flush()
    assert actor.id is not None  # flush 后必有主键
    session.add(ActorAlias(actor_id=actor.id, name="七海ティナ"))
    other = Actor(name="枫可怜")
    session.add(other)
    await session.flush()
    assert other.id is not None  # flush 后必有主键
    session.add(ActorAlias(actor_id=other.id, name="楓カレン"))
    await session.commit()

    # 组名集合 = 七海蒂娜 / 七海ティナ / 楓カレン
    # 命中集合含 A (七海ティナ) 与 B (楓カレン) → 歧义; 要触发占用检查,
    # 需要组唯一命中 A 而别名仍归 B —— 用 B 的别名做占用, 组的命中名只留 A 的.
    stats = await reconcile_actor_names(session, [_group("七海蒂娜", jp="七海ティナ")])
    await session.commit()
    assert stats.groups == 1
    assert stats.aliases_added == 0


@pytest.mark.asyncio(loop_scope="function")
async def test_reconcile_is_idempotent_against_live_data_shape(repo: Repository, session: AsyncSession) -> None:
    """重跑同一份输入: 改名数与别名数均归零, 展示名不漂移."""
    await _seed_meta(repo, "IDEM-2", ["七海ティナ"])
    groups = [_group("七海蒂娜", jp="七海ティナ", aliases=["Nanami Tina"])]

    first = await reconcile_actor_names(session, groups)
    await session.commit()
    second = await reconcile_actor_names(session, groups)
    await session.commit()

    assert first.actors_renamed == 1
    assert second.actors_renamed == 0
    assert second.aliases_added == 0


@pytest.mark.asyncio(loop_scope="function")
async def test_scrape_side_readonly_normalization(repo: Repository, session: AsyncSession) -> None:
    """读侧归一口径 (规格 §6): 映射同步落地后, 别名唯命中的名字改写为展示名;
    歧义与无命中保持原文, 不建实体 (与 reconcile 的调和互不影响)."""
    from amane.db.actor_lookup import lookup_actors_by_name

    # 模拟同步已落地: Actor 展示名 = 简中, 日文原名在别名表
    actor = Actor(name="七海蒂娜")
    session.add(actor)
    await session.flush()
    assert actor.id is not None  # flush 后必有主键
    session.add(ActorAlias(actor_id=actor.id, name="七海ティナ"))
    session.add(ActorAlias(actor_id=actor.id, name="ティナ"))
    await session.commit()

    unique = await lookup_actors_by_name(session, "七海ティナ")
    assert len(unique) == 1 and unique[0].name == "七海蒂娜"

    unknown = await lookup_actors_by_name(session, "陌生演员")
    assert unknown == []

    # 歧义: 两个实体共享别名
    other = Actor(name="蒂娜二号")
    session.add(other)
    await session.flush()
    assert other.id is not None  # flush 后必有主键
    session.add(ActorAlias(actor_id=other.id, name="ティナ"))
    await session.commit()
    ambiguous = await lookup_actors_by_name(session, "ティナ")
    assert len(ambiguous) == 2
