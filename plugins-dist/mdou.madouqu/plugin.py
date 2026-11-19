"""麻豆区 (madouqu.com) 影片元数据来源.

站内形态: 条目标题以番号开头 (``MD-0362 踢爆！…``), 正文首行写明番号 / 片名 / 出演者
(``麻豆番号：MD-0362`` / ``麻豆片名：…`` / ``麻豆女郎：梁幂、苡若、欣晴、乔乔``), 标题下的
标签栏列出出演者与分类, 封面写在 ``og:image``.

出演者直接取正文「麻豆女郎」一行 —— 该行只列出演者, 与标签栏混在一起的题材标签不冲突.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, ClassVar

from parsel import Selector
from pydantic import BaseModel

from amane.plugin import (
    FailureReason,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    film_actors,
)

if TYPE_CHECKING:
    # 类型检查期用绝对导入: 插件目录名带点, 相对导入在静态分析里解析不了,
    # 会让基类变成未知类型, 连带成员访问检查失效.
    from madou_family import MadouConfig, MadouProvider, SiteProfile, split_title
else:
    from .madou_family import MadouConfig, MadouProvider, SiteProfile, split_title

#: 正文里的字段行: ``麻豆番号：`` / ``麻豆片名：`` / ``麻豆女郎：``.
#: 站点正文用简体「号」(U+53F7), 与繁体「號」(U+865F) 不是同一个字.
_NUMBER_LABEL_RE = re.compile(r"麻豆番?号：\s*(?P<value>\S+)")
_TITLE_LABEL_RE = re.compile(r"麻豆片名：\s*(?P<value>.+)")
#: 出演者栏的标签名与标签链接形态.
_ACTORS_LABEL = "麻豆女郎"
_TAG_LINK_RE = re.compile(r"/video/tag/")
#: 站内没有该条目时的页面标记.
_MISSING_MARKERS = ("未找到页面", "页面没有找到", "Nothing Found")


class _MadouquProvider(MadouProvider):
    """麻豆区的页面取值."""

    profile: ClassVar[SiteProfile] = SiteProfile(
        name="麻豆区",
        base_url="https://madouqu.com",
        search_path="/?s={query}",
        prefix_hyphen=True,
    )

    def entries(self, html: str) -> list[tuple[str, str]]:
        """检索结果里的 (详情页地址, 条目标题)."""
        selector = Selector(text=html)
        results: list[tuple[str, str]] = []
        for link in selector.css("article.resource-card h2 a"):
            href = link.attrib.get("href", "")
            title = link.css("::text").get() or ""
            if href and title:
                results.append((href, title.strip()))
        return results

    def detail_entry(self, html: str, url: str) -> MediaMetadata | None:
        """详情页 → 条目; 站内没有该条目时返回 None, 结构不可解析时抛 SourceError."""
        selector = Selector(text=html)
        page_title = selector.css("title::text").get() or ""
        if any(marker in page_title for marker in _MISSING_MARKERS):
            return None

        body = " ".join(selector.css("div.entry-content ::text").getall())
        number = self._number(body, selector)
        title = self._title(body, selector)
        if number is None or title is None:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页缺少番号或片名")

        cover = selector.css('meta[property="og:image"]::attr(content)').get()
        studio = selector.css("header.entry-header .card-meta .category-label::text").get()
        release = selector.css("header.entry-header .card-meta time::text").get()
        actors = self._actors(selector)

        return MediaMetadata(
            number=number,
            title=title,
            actors=film_actors(actors),
            studio=self.studio_or_default(studio.strip() if studio else None),
            release=release.strip() if release else None,
            poster_urls=[cover] if cover else [],
            source_url=url,
        )

    @staticmethod
    def _number(body: str, selector: Selector) -> str | None:
        """番号: 正文「麻豆番号」一行, 缺省取标题开头的番号."""
        match = _NUMBER_LABEL_RE.search(body)
        if match is not None:
            return match.group("value").strip()
        heading = selector.css("h1::text").get()
        if not heading:
            return None
        number, _ = split_title(heading)
        return number

    @staticmethod
    def _title(body: str, selector: Selector) -> str | None:
        """片名: 正文「麻豆片名」一行, 缺省取标题里番号之后的文字."""
        match = _TITLE_LABEL_RE.search(body)
        if match is not None:
            value = match.group("value").strip()
            if value:
                return value
        heading = selector.css("h1::text").get()
        if not heading:
            return None
        _, title = split_title(heading)
        return title or None

    @staticmethod
    def _actors(selector: Selector) -> list[str]:
        """出演者: 正文「麻豆女郎」一行的标签链接 —— 该栏只列出演者, 与题材标签不混."""
        for paragraph in selector.css("div.entry-content p"):
            texts = paragraph.css("::text").getall()
            if not texts or not texts[0].strip().startswith(_ACTORS_LABEL):
                continue
            names = [
                link.css("::text").get() or ""
                for link in paragraph.css("a")
                if _TAG_LINK_RE.search(link.attrib.get("href", ""))
            ]
            return [name.strip() for name in names if name.strip()]
        return []


class Plugin(FilmSourcePlugin):
    """麻豆区来源插件."""

    config_model = MadouConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="mdou.madouqu",
            name="麻豆区",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"chinese"}),
            urls=("https://madouqu.com",),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return _MadouquProvider(context, MadouConfig.model_validate(config))
