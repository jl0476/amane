"""麻豆族 (Madou / Madouqu) 共享骨架.

两站同属一个制作方: 条目形态一致 (族码 + 片名 + 演员名 + 标签), 页面同属 WordPress.
骨架只管「检索 → 详情 → 命中判定 → 失败语义」, 页面取值由各站的 provider 实现.

本文件在两个插件目录里各有一份**内容相同**的副本: 插件按目录独立分发, 安装 API 只复制
单个目录, 共享模块无法跨目录引用. ``tests/plugins/test_site_plugins.py`` 断言两份副本逐字节
相同, 防止改一份漏一份.

站点域名多变体, 走 ``scraping.site_config.<插件 id>.base_url`` (宿主 host 键控通道):
部署侧改域名即可, 插件不写死域名.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from amane.plugin import (
    FetchOptions,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
)

#: 站内番号的书写形态: 字母族码 + 数字, 数字段后可带一节后缀 (``MD0180-4``).
_NUMBER_RE = re.compile(r"^[A-Za-z]{1,6}[-]?\d{2,6}(?:-\d{1,3})?$")
#: 条目标题开头的番号与片名: 番号之后到标题结束.
_TITLE_SPLIT_RE = re.compile(r"^(?P<number>[A-Za-z]{1,6}[-]?\d{2,6}(?:-\d{1,3})?)\s*(?P<title>.*)$")
#: 族码与数字段之间的连字符: 两站的收录写法不同.
_PREFIX_HYPHEN_RE = re.compile(r"^([A-Za-z]+)-(\d)")
#: 族码与数字段之间缺连字符的形态.
_PREFIX_GAP_RE = re.compile(r"^([A-Za-z]+)(\d)")


class MadouConfig(BaseModel):
    """麻豆族插件的站点个性化参数.

    cookie / 代理 / 域名不在这里 —— 它们走 ``scraping.site_config.<插件 id>``.
    """

    model_config = ConfigDict(extra="forbid")

    search_variants: int = Field(default=2, ge=1, le=5)
    """检索词尝试次数上限: 站内写法在前, 入参原样随后, 命中即止."""

    result_limit: int = Field(default=10, ge=1, le=50)
    """单次检索最多读取的结果条目数."""

    studio: str | None = Field(default=None, min_length=1)
    """片商覆写值: 设置后取代站内分类名 (站内分类名是站点自定的, 与通用片商名未必一致)."""


@dataclass(frozen=True, slots=True)
class SiteProfile:
    """一站的差异配置."""

    name: str
    """站点显示名."""

    base_url: str
    """站点根地址 (无末尾斜杠); 站点配置给了 base_url 时以配置为准."""

    search_path: str
    """检索路径模板, ``{query}`` 是检索词."""

    prefix_hyphen: bool
    """族码与数字段之间是否带连字符: 两站的收录写法不同 (``MD0362`` 与 ``MD-0362``)."""


class MadouProvider(FilmSourceProvider):
    """麻豆族来源的公共实现.

    命中判定与失败语义在骨架里统一: 检索无匹配条目返 None, 详情页明确表示没有该条目返 None,
    详情页结构不可解析抛 ``SourceError``, 详情页的番号与入参不一致同样返 None (拿到的不是同一部).
    """

    profile: ClassVar[SiteProfile]

    def __init__(self, context: PluginContext, config: MadouConfig) -> None:
        self._context = context
        self._config = config
        site_config = context.site_config
        configured = site_config.base_url.strip() if site_config and site_config.base_url else ""
        self._base_url = configured.rstrip("/") if configured else self.profile.base_url

    # -- 检索 ---------------------------------------------------------------

    def search_terms(self, number: str) -> tuple[str, ...]:
        """检索词: 站内写法在前, 入参原样随后.

        站内写法只改族码与数字段之间的连字符 —— 数字段之后的后缀连字符是番号的一部分
        (``MD0180-4`` 与 ``MD01804`` 是两部不同的片), 不动.
        """
        stripped = number.strip()
        terms = tuple(dict.fromkeys(term for term in (self.site_form(stripped), stripped) if term))
        return terms[: self._config.search_variants]

    def site_form(self, number: str) -> str:
        """该站收录的番号写法: 族码与数字段之间带不带连字符."""
        upper = number.strip().upper()
        if self.profile.prefix_hyphen:
            return _PREFIX_GAP_RE.sub(r"\1-\2", upper)
        return _PREFIX_HYPHEN_RE.sub(r"\1\2", upper)

    def studio_or_default(self, parsed: str | None) -> str | None:
        """片商: 配置里的覆写值优先, 其次站内分类名."""
        if self._config.studio:
            return self._config.studio
        return parsed

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        """检索命中则取详情; 未命中返回 None, 详情结构不可解析抛 SourceError."""
        number = query.number.strip()
        if not number:
            return None
        url = await self._search(number)
        if url is None:
            return None
        return await self._scrape(url, number)

    async def _search(self, number: str) -> str | None:
        """按检索词逐个检索; 条目标题里的番号与入参同一部才算命中."""
        for term in self.search_terms(number):
            html = await self._get(self._search_url(term))
            for href, title in self.entries(html)[: self._config.result_limit]:
                if self.same_number(title, number):
                    return href
        return None

    def _search_url(self, term: str) -> str:
        return f"{self._base_url}{self.profile.search_path.format(query=quote(term))}"

    async def _get(self, url: str) -> str:
        """取页面正文; cookie 由站点配置逐请求显式传参."""
        site_config = self._context.site_config
        cookies = dict(site_config.cookie) if site_config and site_config.cookie else None
        return await self._context.http_client.get_html(url, cookies=cookies)

    # -- 详情 ---------------------------------------------------------------

    async def _scrape(self, url: str, number: str) -> MediaMetadata | None:
        """取详情页并解析; 页面明确没有该条目返 None, 结构不可解析抛 SourceError.

        详情页的番号与入参不一致时返 None —— 拿到的不是同一部.
        """
        html = await self._get(url)
        entry = self.detail_entry(html, url)
        if entry is None:
            return None
        if entry.number and not self.same_number_text(entry.number, number):
            return None
        await self.enrich(entry, html)
        return entry

    async def enrich(self, entry: MediaMetadata, html: str) -> None:
        """站点专属的字段补全 (演员等).

        详情页正文已取到, 传入正文以免补全阶段重复请求同一页.
        """

    def detail_entry(self, html: str, url: str) -> MediaMetadata | None:
        """解析详情页; 返回 None 表示站内没有该条目.

        结构不可解析时抛 ``SourceError`` —— 与「站内没有该条目」是两种后果, 不合并.
        """
        raise NotImplementedError

    def entries(self, html: str) -> list[tuple[str, str]]:
        """检索结果里的 (详情页地址, 条目标题); 由各站的 provider 实现."""
        raise NotImplementedError

    # -- 番号判定 -----------------------------------------------------------

    @staticmethod
    def title_number(title: str) -> str | None:
        """条目标题开头的番号; 开头不是番号形态时返回 None."""
        match = _TITLE_SPLIT_RE.match(title.strip())
        if match is None:
            return None
        number = match.group("number")
        return number if _NUMBER_RE.fullmatch(number) else None

    @classmethod
    def same_number(cls, title: str, number: str) -> bool:
        """标题里的番号与入参是否同一部."""
        found = cls.title_number(title)
        return found is not None and cls.same_number_text(found, number)

    @classmethod
    def same_number_text(cls, found: str, number: str) -> bool:
        """两个番号是否同一部: 归一后比较."""
        return cls.canonical(found) == cls.canonical(number)

    @staticmethod
    def canonical(number: str) -> str:
        """番号归一: 转大写, 去族码与数字段之间的连字符.

        只动这一处连字符 —— 数字段之后的后缀连字符是番号的一部分 (``MD0180-4`` 与 ``MD01804``
        是两部不同的片).
        """
        return _PREFIX_HYPHEN_RE.sub(r"\1\2", number.strip().upper())


def split_title(title: str) -> tuple[str | None, str]:
    """条目标题 → (番号, 片名); 开头不是番号形态时番号为 None."""
    match = _TITLE_SPLIT_RE.match(title.strip())
    if match is None:
        return None, title.strip()
    number = match.group("number")
    if not _NUMBER_RE.fullmatch(number):
        return None, title.strip()
    return number, match.group("title").strip()
