"""麻豆社 (madou.club) 影片元数据来源.

站内形态: 条目标题以番号开头 (``MD0362 踢爆 …``), 演员名与题材标签同处标签栏, 封面写在
页面脚本的 ``shareimage`` 里, 分类写在标题下的 ``分类：`` 一栏.

演员名不在详情页单独列出 —— 标签栏把出演者与题材混在一起 (``乔乔`` 与 ``少妇`` 同形).
可靠信号在播放页: 详情页的 iframe 指向播放页, 播放页标题 = 详情页标题 + 末尾的出演者段
(``… 少林肉棒替女信徒消灾解厄 梁冪 苡若 欣晴 乔乔.mp4在线播放``).
因此出演者 = 播放页标题里详情页标题**没有**的那一段, 再与标签栏交叉核对 (出演者必在标签栏里),
并剔除站内热门标签云里的题材词.

详情页的 slug 带中文, 长中文地址被上游拒绝, 因此检索一律走「搜索 → 从结果取详情链接」路径,
不自行拼详情地址.
"""

from __future__ import annotations

import re
from typing import ClassVar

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

from .madou_family import MadouConfig, MadouProvider, SiteProfile, split_title

#: 播放页标题里的片名后缀 (``…mp4在线播放`` / ``…TS在线播放``).
_DASH_SUFFIX_RE = re.compile(r"\.(?:mp4|TS|MKV|avi|wmv|mov|flv|webm)在线播放$", re.IGNORECASE)
#: 站内没有该条目时的页面标记.
_MISSING_MARKERS = ("未找到页面", "页面没有找到", "Nothing Found")


def _extras(detail_title: str, dash_title: str) -> list[str]:
    """播放页标题里详情页标题没有的那一段 (逐词比对, 同形词各扣一个)."""
    cleaned = _DASH_SUFFIX_RE.sub("", dash_title).strip()
    pool = detail_title.split()
    extras: list[str] = []
    for word in cleaned.split():
        if word in pool:
            pool.remove(word)
        else:
            extras.append(word)
    return extras


def trailing_actors(detail_title: str, dash_title: str, tags: list[str], popular: list[str]) -> list[str]:
    """出演者: 播放页标题末尾的一段标签词, 且不在站内热门标签云里.

    题材词与出演者在标签栏里同形, 只有热门标签云能把两者分开 —— 取不到热门标签云时
    返回空列表 (宁缺勿猜).
    """
    if not popular:
        return []
    known = set(tags)
    excluded = set(popular)
    run: list[str] = []
    for word in reversed(_extras(detail_title, dash_title)):
        if word not in known:
            break
        run.append(word)
    return [word for word in reversed(run) if word not in excluded]


class _MadouProvider(MadouProvider):
    """麻豆社的页面取值."""

    profile: ClassVar[SiteProfile] = SiteProfile(
        name="麻豆社",
        base_url="https://madou.club",
        search_path="/?s={query}",
        prefix_hyphen=False,
    )

    def entries(self, html: str) -> list[tuple[str, str]]:
        """检索结果里的 (详情页地址, 条目标题)."""
        selector = Selector(text=html)
        results: list[tuple[str, str]] = []
        for link in selector.css("article.excerpt h2 a"):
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
        heading = selector.css("h1.article-title::text").get()
        if not heading:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页缺少标题")
        number, title = split_title(heading)
        if number is None:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页标题不以番号开头")

        tags = [text.strip() for text in selector.css("div.article-tags a::text").getall() if text.strip()]
        cover = selector.css("script::text").re_first(r"shareimage\s*:\s*'(?P<url>[^']+)'")
        studio = selector.css("span.item-3 a::text").get()

        return MediaMetadata(
            number=number,
            title=title or None,
            studio=self.studio_or_default(studio.strip() if studio else None),
            tags=tags,
            poster_urls=[cover] if cover else [],
            source_url=url,
        )

    async def enrich(self, entry: MediaMetadata, html: str) -> None:
        """出演者在播放页的标题里; 详情页正文已取到, 不重复请求同一页."""
        selector = Selector(text=html)
        heading = selector.css("h1.article-title::text").get() or ""
        popular = [
            text.strip() for text in selector.css("div.tagcloud a.tag-cloud-link::text").getall() if text.strip()
        ]
        actors = await self._dash_actors(selector, heading, popular, entry.tags)
        if actors:
            entry.actors = film_actors(actors)

    async def _dash_actors(self, selector: Selector, heading: str, popular: list[str], tags: list[str]) -> list[str]:
        """播放页标题末尾的出演者段."""
        dash_url = selector.css("article.article-content iframe::attr(src)").get()
        if not dash_url:
            return []
        dash = Selector(text=await self._get(dash_url))
        dash_title = dash.css("title::text").get()
        if not dash_title:
            return []
        return trailing_actors(heading, dash_title, tags, popular)


class Plugin(FilmSourcePlugin):
    """麻豆社来源插件."""

    config_model = MadouConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="mdou.madou",
            name="麻豆社",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"chinese"}),
            urls=("https://madou.club", "https://dash.madou.club"),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return _MadouProvider(context, MadouConfig.model_validate(config))
