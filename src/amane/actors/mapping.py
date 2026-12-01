"""演员名映射的双源解析与合并.

两个社区数据源 (格式不同, 语义相同 —— 一组 = 一名多形等价):
- **jam**: li-peifeng/Jav-Actors-Mapping 的 ``actor-mapping.xml``, `<actor>` 分组包裹
  `<a zh_cn zh_tw jp keyword …/>` (2.8 万组, 周更, 主源).
- **mdc**: mdcx 系 (mdcx-new) 的 ``mapping_actor.xml``, 根 `<actor>` 下平铺
  `<a zh_cn zh_tw jp keyword …/>` (~5.3k 组, 辅源), keyword 习惯带首尾逗号.

合并规则: jam 优先 —— mdc 组与 jam 组共享任一名字时, 其别名并入 jam 组、
zh_cn 不一致记冲突 notice 且该 mdc 组的展示名不生效; 无交集的 mdc 组原样补入.
名字匹配以 strip + casefold 归一 (拉丁拼写大小写差异视为同名).
"""

import xml.etree.ElementTree as ET
from enum import StrEnum

from pydantic import BaseModel, Field

MAPPING_SOURCES: tuple[str, ...] = ("jam", "mdc")
"""数据源标识; 顺序即优先级 (jam 主源)."""


class MappingNoticeKind(StrEnum):
    CONFLICT_SKIPPED = "conflict_skipped"
    """该组与高优先级源冲突 (共享名字但展示名不同), 整组跳过."""
    BAD_ENTRY = "bad_entry"
    """组内条目缺关键字段 (zh_cn 为空等), 单条跳过."""
    GENERIC_SKIPPED = "generic_skipped"
    """条目是占位名 (不知名的某人), 不归一到具体的人."""


class MappingNotice(BaseModel):
    kind: MappingNoticeKind
    source: str
    detail: str = ""


class MappingGroup(BaseModel):
    """一名多形等价组: 展示名 + 全部可出现形式."""

    zh_cn: str
    zh_tw: str | None = None
    jp: str | None = None
    aliases: list[str] = Field(default_factory=list)
    source: str


def _norm(name: str) -> str:
    return name.strip().casefold()


#: 占位名: 指代「不知名的某人」或「可能另一个人」, 而非某个具体的人.
#: 源里作为个别条目的别名出现, 归一时会把几十个不同的人塞进同一个实体 ——
#: 通用名不是某个人的别名, 只作占位.
GENERIC_NAME_MARKERS: tuple[str, ...] = (
    "【男優】",
    "【同名異人】",
    "同名別人",
    "数据错误",
    "未知男優",
    "未知男优",
    "未知女優",
    "unknown actor",
    "unknown actress",
)
"""占位名标记; 名字里含任一标记即视为通用名 (简繁两种写法都收).

``【誤認注意】`` 不在此列 —— 那条标记的是「同名可能认错」, 指的仍是真人,
名字本身属于该人; ``【同名異人】`` 才是「这可能是另一个人」的占位.
"""


def is_generic_name(name: str) -> bool:
    """该名字是否为「不知名的某人」占位, 而非某个具体的人."""
    lowered = _norm(name)
    return any(_norm(marker) in lowered for marker in GENERIC_NAME_MARKERS)


def _aliases_of(keyword: str | None, display: list[str]) -> list[str]:
    """keyword 逗号分隔 → 别名清单: 去空/去重/去掉与展示名重复的项, 保序."""
    out: list[str] = []
    for part in (keyword or "").split(","):
        name = part.strip()
        if not name or _norm(name) in {_norm(d) for d in display} or name in out:
            continue
        out.append(name)
    return out


def parse_mapping_xml(xml_text: str, source: str) -> tuple[list[MappingGroup], list[MappingNotice]]:
    """解析单一源的映射 XML; 返回 (组清单, 通知).

    两源的条目都是 `<a>` 自闭合标签 + 同名属性集, 差异只在包裹层级与
    keyword 的逗号习惯, 因此共用一套条目解析; 按源取不同的条目定位.
    """
    root = ET.fromstring(xml_text)
    entries = root.findall(".//a") if source == "jam" else root.findall("a")
    groups: list[MappingGroup] = []
    notices: list[MappingNotice] = []
    for entry in entries:
        zh_cn = (entry.get("zh_cn") or "").strip()
        if not zh_cn:
            notices.append(MappingNotice(kind=MappingNoticeKind.BAD_ENTRY, source=source, detail="zh_cn 为空"))
            continue
        if is_generic_name(zh_cn):
            notices.append(MappingNotice(kind=MappingNoticeKind.GENERIC_SKIPPED, source=source, detail=zh_cn))
            continue
        zh_tw = (entry.get("zh_tw") or "").strip() or None
        jp = (entry.get("jp") or "").strip() or None
        display = [n for n in (zh_cn, zh_tw, jp) if n]
        aliases = [name for name in _aliases_of(entry.get("keyword"), display) if not is_generic_name(name)]
        group = MappingGroup(
            zh_cn=zh_cn,
            zh_tw=zh_tw,
            jp=jp,
            aliases=aliases,
            source=source,
        )
        groups.append(group)
    return groups, notices


def merge_mapping_sources(
    primary: list[MappingGroup],
    secondary: list[MappingGroup],
    *,
    secondary_source: str = "mdc",
) -> tuple[list[MappingGroup], list[MappingNotice]]:
    """按名字归一两源: 主源组原样保留; 辅源组与主源共享任一名字时并入其别名
    (展示名不同即记冲突 notice 且该组展示名不生效), 无交集的组原样补入.

    返回 (合并组清单, 通知). 输入顺序即优先级.
    """
    notices: list[MappingNotice] = []
    index: dict[str, int] = {}
    merged: list[MappingGroup] = []
    for group in primary:
        for name in (group.zh_cn, group.zh_tw, group.jp, *group.aliases):
            if name:
                index[_norm(name)] = len(merged)
        merged.append(group)

    for group in secondary:
        hit: int | None = None
        for name in (group.zh_cn, group.zh_tw, group.jp, *group.aliases):
            if name and (slot := index.get(_norm(name))) is not None:
                hit = slot
                break
        if hit is None:
            merged.append(group)
            for name in (group.zh_cn, group.zh_tw, group.jp, *group.aliases):
                if name:
                    index[_norm(name)] = len(merged) - 1
            continue
        target = merged[hit]
        if target.zh_cn != group.zh_cn:
            notices.append(
                MappingNotice(
                    kind=MappingNoticeKind.CONFLICT_SKIPPED,
                    source=secondary_source,
                    detail=f"{group.jp or group.zh_cn}: {group.zh_cn} ≠ {target.zh_cn}",
                )
            )
            continue
        known = {_norm(n) for n in (target.zh_cn, target.zh_tw, target.jp, *target.aliases) if n}
        for name in (*group.aliases, group.jp, group.zh_tw):
            if name and _norm(name) not in known:
                target.aliases.append(name)
                known.add(_norm(name))
    return merged, notices


def parse_and_merge_sources(
    sources: dict[str, str],
) -> tuple[list[MappingGroup], list[MappingNotice]]:
    """按 `MAPPING_SOURCES` 优先级解析多源文本并合并; 缺失的源静默跳过."""
    ordered = [(s, sources[s]) for s in MAPPING_SOURCES if sources.get(s)]
    if not ordered:
        return [], []
    groups: list[MappingGroup] = []
    notices: list[MappingNotice] = []
    first_source, first_text = ordered[0]
    groups, first_notices = parse_mapping_xml(first_text, first_source)
    notices.extend(first_notices)
    for source, text in ordered[1:]:
        more, more_notices = parse_mapping_xml(text, source)
        notices.extend(more_notices)
        groups, merge_notices = merge_mapping_sources(
            groups, more, secondary_source=source if source != MAPPING_SOURCES[0] else MAPPING_SOURCES[1]
        )
        notices.extend(merge_notices)
    return groups, notices
