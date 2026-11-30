"""演员名映射: 双源解析与合并的表测试."""

import pytest

from amane.actors.mapping import (
    MappingNoticeKind,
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
    """真实全量样本 (若本地缓存存在): 两源可解析且规模与取证一致 (27,986 / 5,351 组)."""
    from pathlib import Path

    jam_file = Path("/dev/shm/jam-mapping.xml")
    mdc_file = Path("/dev/shm/mdcxnew-actor.xml")
    if not jam_file.exists() or not mdc_file.exists():
        pytest.skip("本地全量样本未缓存")
    jam, _ = parse_mapping_xml(jam_file.read_text(encoding="utf-8"), "jam")
    mdc, _ = parse_mapping_xml(mdc_file.read_text(encoding="utf-8"), "mdc")
    assert len(jam) == 27986
    assert len(mdc) == 5351
