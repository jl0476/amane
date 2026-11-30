"""演员名映射: 双源解析与合并的表测试."""

import pytest

from amane.actors.mapping import (
    MappingNoticeKind,
    is_generic_name,
    merge_mapping_sources,
    parse_mapping_xml,
)

_JAM = """<?xml version="1.0" encoding="UTF-8"?>
<actor-mapping>
  <actor>
    <a zh_cn="七海蒂娜" zh_tw="七海蒂娜" jp="七海ティナ" keyword="七海ティナ,七海蒂娜,Nanami Tina" page_id="abc1" verified="1" />
    <a zh_cn="枫可怜" zh_tw="楓可憐" jp="楓カレン" keyword="楓カレン,枫可怜,楓可憐,Karen Kaede" />
    <a zh_tw="繁中 Only" keyword="繁中 Only" />
  </actor>
  <actor-blacklist>
  </actor-blacklist>
</actor-mapping>
"""

_MDC = """<?xml version='1.0' encoding='utf-8'?>
<actor>
  <a zh_cn="女优" zh_tw="女優" jp="女優" keyword=",AV女優,女优,女優," href="x" />
  <a zh_cn="七海蒂娜" zh_tw="七海蒂娜" jp="七海ティナ" keyword=",七海ティナ,ティナ," href="y" />
  <a zh_cn="枫卡莲" zh_tw="楓可憐" jp="楓カレン" keyword=",楓カレン,枫卡莲," href="z" />
</actor>
"""


def test_parse_jam_sample() -> None:
    groups, notices = parse_mapping_xml(_JAM, "jam")
    # 缺 zh_cn 的条目 (繁中 Only) 单条跳过并记 notice
    assert [n.kind for n in notices] == [MappingNoticeKind.BAD_ENTRY]
    assert len(groups) == 2
    tina = groups[0]
    assert tina.zh_cn == "七海蒂娜"
    assert tina.jp == "七海ティナ"
    assert tina.aliases == ["Nanami Tina"]  # 与展示名/日文名重复的项已去重
    assert groups[1].aliases == ["Karen Kaede"]


def test_parse_mdc_sample_strips_comma_padding() -> None:
    """mdc 源 keyword 带首尾逗号: 空段剔除, 不产生空别名."""
    groups, notices = parse_mapping_xml(_MDC, "mdc")
    assert notices == []
    assert groups[0].aliases == ["AV女優"]  # 女优/女優 与展示名同形, 去重
    assert groups[1].aliases == ["ティナ"]


def test_parse_bad_entry_reports_notice(tmp_path) -> None:
    groups, notices = parse_mapping_xml(
        '<?xml version="1.0"?><actor-mapping><actor><a keyword="x"/></actor></actor-mapping>', "jam"
    )
    assert groups == []
    assert [n.kind for n in notices] == [MappingNoticeKind.BAD_ENTRY]


def test_merge_mdc_extends_jam_aliases() -> None:
    """同组异名: mdc 的别名并入 jam 组, 展示名以 jam 为准."""
    jam, _ = parse_mapping_xml(_JAM, "jam")
    mdc, _ = parse_mapping_xml(_MDC, "mdc")
    merged, notices = merge_mapping_sources(jam, mdc, secondary_source="mdc")
    tina = next(g for g in merged if g.zh_cn == "七海蒂娜")
    assert "ティナ" in tina.aliases
    # 展示名冲突 (楓カレン: jam=枫可怜 vs mdc=枫卡莲) → mdc 该组跳过并记 notice
    # 冲突组整组跳过 (规格 §2): mdc 的展示名与别名都不并入
    kaede = next(g for g in merged if g.jp == "楓カレン")
    assert kaede.zh_cn == "枫可怜"
    assert "枫卡莲" not in kaede.aliases
    assert any(n.kind is MappingNoticeKind.CONFLICT_SKIPPED and "枫卡莲" in n.detail for n in notices)


def test_merge_mdc_only_group_appended() -> None:
    """无交集的 mdc 组原样补入 (含其别名)."""
    jam, _ = parse_mapping_xml(_JAM, "jam")
    mdc, _ = parse_mapping_xml(_MDC, "mdc")
    merged, _ = merge_mapping_sources(jam, mdc, secondary_source="mdc")
    assert any(g.zh_cn == "女优" and g.aliases == ["AV女優"] for g in merged)


def test_parse_real_sample_scale() -> None:
    """真实全量样本 (若本地缓存存在): 两源可解析且规模与取证一致.

    jam 27,986 条全量; mdc 5,351 条里有 1 条展示名是占位名 (``未知男优``),
    按通用名规则跳过 → 剩 5,350 组.
    """
    from pathlib import Path

    jam_file = Path("/dev/shm/jam-mapping.xml")
    mdc_file = Path("/dev/shm/mdcxnew-actor.xml")
    if not jam_file.exists() or not mdc_file.exists():
        pytest.skip("本地全量样本未缓存")
    jam, _ = parse_mapping_xml(jam_file.read_text(encoding="utf-8"), "jam")
    mdc, _ = parse_mapping_xml(mdc_file.read_text(encoding="utf-8"), "mdc")
    assert len(jam) == 27986
    assert len(mdc) == 5350


def test_parse_drops_generic_aliases() -> None:
    """占位名 (不知名的某人) 不作为某个人的别名落库.

    源里 ``【男優】`` 出现在几十个条目的别名中; 归一时挂上去等于宣称这些
    条目同属一人, 把几十个不同的人并进同一个实体.
    """
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<actor-mapping>
  <actor>
    <a zh_cn="北山シロ" zh_tw="北山シロ" jp="北山シロ" keyword="北山シロ,Shiro Kitayama,【男優】" />
    <a zh_cn="阿部智広" zh_tw="阿部智広" jp="阿部智広" keyword="阿部智広,【男優】" />
  </actor>
</actor-mapping>
"""
    groups, notices = parse_mapping_xml(xml, "jam")
    assert [n.kind for n in notices] == []
    assert groups[0].aliases == ["Shiro Kitayama"]
    assert groups[1].aliases == []


def test_parse_skips_generic_entry() -> None:
    """展示名本身是占位名的条目整条跳过 (它不指任何具体的人)."""
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<actor-mapping>
  <actor>
    <a zh_cn="未知男优" zh_tw="未知男優" jp="未知男優" keyword="未知男优" />
    <a zh_cn="七海蒂娜" zh_tw="七海蒂娜" jp="七海ティナ" keyword="七海ティナ" />
  </actor>
</actor-mapping>
"""
    groups, notices = parse_mapping_xml(xml, "jam")
    assert [g.zh_cn for g in groups] == ["七海蒂娜"]
    assert [n.kind for n in notices] == [MappingNoticeKind.GENERIC_SKIPPED]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("【男優】", True),
        ("【同名異人】", True),
        ("同名別人", True),
        ("数据错误", True),
        ("未知男优", True),
        ("未知女優", True),
        ("未知男優（ confundido）", True),
        # 【誤認注意】标的是「同名可能认错」, 指的仍是真人, 不算占位
        ("みお【誤認注意】", False),
        ("はなちゃん【誤認注意】", False),
        ("七海ティナ", False),
        ("有沢唯", False),
    ],
)
def test_is_generic_name(name: str, expected: bool) -> None:
    assert is_generic_name(name) is expected


def test_parse_drops_same_name_different_person_alias() -> None:
    """``【同名異人】`` 被 86 个组共用 —— 挂上去等于宣称这 86 个人同属一人.

    该别名指「可能另一个人」, 不是某个人的别名, 解析期即剔除.
    """
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<actor>
  <a zh_cn="仓本堇" zh_tw="倉本堇" jp="倉本堇" keyword="仓本堇,【同名異人】" href="a" />
  <a zh_cn="あいか" zh_tw="あいか" jp="あいか" keyword="あいか,【同名異人】" href="b" />
</actor>
"""
    groups, notices = parse_mapping_xml(xml, "mdc")
    assert notices == []
    assert groups[0].aliases == []
    assert groups[1].aliases == []
