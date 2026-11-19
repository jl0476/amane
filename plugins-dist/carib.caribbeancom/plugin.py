"""カリビアンコム (caribbeancom.com) 影片元数据来源.

站内形态: 条目按**影片 ID** 组织, 详情页地址即 ``/moviepages/<影片 ID>/index.html``.
影片 ID 形如 ``120916-001`` (六位日期段 + 分隔符 + 三位序号段), 同一批兄弟频道
(天然むすめ / ムラムラ / パコパコママ) 用下划线写法 (``101526_01``).

页脚形态: 详情页的规格表逐行列出「出演 / 配信日 / 再生時間 / シリーズ / タグ」;
片名在 ``h1[itemprop=name]``, 简介在 ``p[itemprop=description]``; 剧照在
``a.gallery-item`` 的 ``href`` (``/moviepages/<ID>/images/l/NNN.jpg``), 播放器的封面
地址在页面脚本里写成 ``/moviepages/<ID>/images/l_l.jpg``.

编号前缀: 站外索引站把来源名写在番号前 (``caribbeancom-120916-001``), 比对与取值前
先剥除 —— 与内置 airav / iqqtv 源同一先例.

编码: 站点响应是 EUC-JP, 取页时显式按该编码解码; 否则片名与演员名全是乱码.
"""

from __future__ import annotations

import re
from typing import ClassVar

from parsel import Selector
from pydantic import BaseModel, ConfigDict, Field

from amane.plugin import (
    FailureReason,
    FetchOptions,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    film_actors,
)

#: 站内影片 ID: 六位日期段 + 分隔符 + 二至三位序号段.
_ID_RE = re.compile(r"^\d{6}[-_]\d{2,3}$")
#: 站外索引写法把来源名写在番号前 (``caribbeancom-120916-001``); 剥除时只认紧跟分隔符或数字的前缀.
_SOURCE_LABEL = "caribbeancom"
#: 详情页地址里的影片 ID.
_DETAIL_ID_RE = re.compile(r"/moviepages/(?P<id>\d{6}[-_]\d{2,3})/")
#: 站内没有该条目时的页面标记.
_MISSING_MARKERS = ("404 NOT FOUND", "ページが見つかりません")
#: 播放时间写法 ``HH:MM:SS``.
_DURATION_RE = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2}):(?P<s>\d{2})$")
#: schema.org 的 ``duration`` 属性是 ISO 8601 时长 (``T00H17M50S`` / ``PT17M50S``).
_ISO_DURATION_RE = re.compile(r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$")


class CaribConfig(BaseModel):
    """Carib 插件的站点个性化参数.

    cookie / 代理 / 浏览器渲染不在这里 —— 它们走 ``scraping.site_config.<插件 id>``.
    """

    model_config = ConfigDict(extra="forbid")

    search_variants: int = Field(default=2, ge=1, le=5)
    """检索词尝试次数上限: 站内写法在前, 入参原样随后, 命中即止."""

    result_limit: int = Field(default=10, ge=1, le=50)
    """单次检索最多读取的结果条目数."""

    studio: str | None = Field(default=None, min_length=1)
    """片商覆写值: 设置后取代站内频道名 (站内频道名是站点自定的, 与通用片商名未必一致)."""


class CaribProvider(FilmSourceProvider):
    """Carib 来源的检索与详情解析."""

    def __init__(self, context: PluginContext, config: CaribConfig) -> None:
        self._context = context
        self._config = config
        site_config = context.site_config
        configured = site_config.base_url.strip() if site_config and site_config.base_url else ""
        self._base_url = (configured or "https://www.caribbeancom.com").rstrip("/")

    # -- 检索 ---------------------------------------------------------------

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        """检索命中则取详情; 未命中返回 None, 详情结构不可解析抛 SourceError."""
        number = query.number.strip()
        site_id = site_id_of(number)
        if site_id is None:
            return None
        url = await self._search(site_id)
        if url is None:
            return None
        return await self._scrape(url, site_id)

    async def _search(self, site_id: str) -> str | None:
        """按检索词逐个检索; 结果条目的影片 ID 与入参同一部才算命中."""
        for term in self._search_terms(site_id):
            html = await self._get(self._search_url(term))
            for href, entry_id in self._entries(html)[: self._config.result_limit]:
                if entry_id == site_id:
                    return href
        return None

    def _search_terms(self, site_id: str) -> tuple[str, ...]:
        """检索词: 站内写法在前, 入参原样随后.

        站内写法只有一处差异 —— 序号段补足三位 (``101526_01`` → ``101526-001``):
        兄弟频道的序号段本就两位, 补足会落到另一部片上, 因此只对原本就短的入参补.
        """
        terms = [site_id, site_id.replace("-", "_")]
        if "-" in site_id:
            terms.append(site_id.replace("-", ""))
        return tuple(dict.fromkeys(term for term in terms if term))[: self._config.search_variants]

    def _search_url(self, term: str) -> str:
        from urllib.parse import quote

        return f"{self._base_url}/search/?q={quote(term)}"

    async def _get(self, url: str) -> str:
        """取页面正文; cookie 由站点配置逐请求显式传参."""
        site_config = self._context.site_config
        cookies = dict(site_config.cookie) if site_config and site_config.cookie else None
        return await self._context.http_client.get_html(url, cookies=cookies, encoding="euc_jp")

    def _entries(self, html: str) -> list[tuple[str, str]]:
        """检索结果里的 (详情页地址, 影片 ID)."""
        selector = Selector(text=html)
        entries: list[tuple[str, str]] = []
        for link in selector.css('a[href*="/moviepages/"]'):
            href = link.attrib.get("href", "")
            match = _DETAIL_ID_RE.search(href)
            if match is None:
                continue
            entries.append((f"{self._base_url}{href}", match.group("id")))
        return entries

    # -- 详情 ---------------------------------------------------------------

    async def _scrape(self, url: str, site_id: str) -> MediaMetadata | None:
        """取详情页并解析; 页面明确没有该条目返 None, 结构不可解析抛 SourceError."""
        html = await self._get(url)
        entry = self._detail_entry(html, url, site_id)
        if entry is None:
            return None
        found = entry.number
        if found != site_id:
            return None
        return entry

    def _detail_entry(self, html: str, url: str, site_id: str) -> MediaMetadata | None:
        """解析详情页; 返回 None 表示站内没有该条目."""
        selector = Selector(text=html)
        page_title = selector.css("title::text").get() or ""
        if any(marker in page_title for marker in _MISSING_MARKERS):
            return None

        title = self._title(selector)
        if not title:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页缺少片名")

        actors = self._actors(selector)
        tags = self._tags(selector)
        series = self._series(selector)
        release = self._release(selector)
        runtime = self._runtime(selector)
        plot = self._plot(selector)
        poster = self._poster(selector, site_id)
        gallery = self._gallery(selector)

        return MediaMetadata(
            number=site_id,
            title=title,
            actors=film_actors(actors),
            studio=self._studio_or_default(),
            release=release,
            runtime=runtime,
            tags=tags,
            series=series,
            plot=plot,
            poster_urls=[poster] if poster else [],
            thumb_urls=gallery,
            source_url=url,
        )

    @staticmethod
    def _title(selector: Selector) -> str | None:
        """片名: 详情页的 ``h1[itemprop=name]``."""
        heading = selector.css('h1[itemprop="name"]::text').get()
        if heading is None:
            return None
        text = heading.strip()
        return text or None

    @staticmethod
    def _spec_text(selector: Selector, title: str) -> str | None:
        """规格表里标题为 ``title`` 那一行的文本."""
        for row in selector.css("li.movie-spec"):
            label = row.css(".spec-title::text").get()
            if label is None or label.strip() != title:
                continue
            parts = [part.strip() for part in row.css(".spec-content ::text").getall()]
            text = " ".join(part for part in parts if part)
            return text or None
        return None

    @staticmethod
    def _actors(selector: Selector) -> list[str]:
        """出演者: 「出演」一行里的演员链接."""
        names: list[str] = []
        for row in selector.css("li.movie-spec"):
            label = row.css(".spec-title::text").get()
            if label is None or label.strip() != "出演":
                continue
            for link in row.css('a[itemprop="actor"] span[itemprop="name"]::text').getall():
                name = link.strip()
                if name:
                    names.append(name)
        return names

    @staticmethod
    def _tags(selector: Selector) -> list[str]:
        """标签: 「タグ」一行里的标签链接."""
        tags: list[str] = []
        for row in selector.css("li.movie-spec"):
            label = row.css(".spec-title::text").get()
            if label is None or label.strip() != "タグ":
                continue
            for link in row.css("a.spec-item::text").getall():
                tag = link.strip()
                if tag:
                    tags.append(tag)
        return tags

    @staticmethod
    def _series(selector: Selector) -> str | None:
        """系列: 「シリーズ」一行里的链接文本."""
        for row in selector.css("li.movie-spec"):
            label = row.css(".spec-title::text").get()
            if label is None or label.strip() != "シリーズ":
                continue
            series = row.css(".spec-content a::text").get()
            if series is None:
                continue
            text = series.strip()
            if text:
                return text
        return None

    @staticmethod
    def _release(selector: Selector) -> str | None:
        """配信日: ``2026/11/19`` 形态, 落库前交给宿主归一."""
        value = selector.css('span[itemprop="uploadDate"]::text').get()
        if value is None:
            return None
        text = value.strip()
        return text or None

    @staticmethod
    def _runtime(selector: Selector) -> int | None:
        """再生時間: 站内在 ``itemprop=duration`` 上给 ISO 8601 时长 (``T00H17M50S``),
        规格表文本是 ``00:17:50``; 两者都换算成**分钟**（与宿主 runtime 口径一致, 秒不进位）。
        """
        content = selector.css('span[itemprop="duration"]::attr(content)').get()
        if content is not None:
            match = _ISO_DURATION_RE.match(content.strip().upper())
            if match is not None:
                hours = int(match.group("h") or 0)
                minutes = int(match.group("m") or 0)
                return hours * 60 + minutes
        value = CaribProvider._spec_text(selector, "再生時間")
        if value is None:
            return None
        match = _DURATION_RE.match(value.strip())
        if match is None:
            return None
        hours = int(match.group("h"))
        minutes = int(match.group("m"))
        return hours * 60 + minutes

    @staticmethod
    def _plot(selector: Selector) -> str | None:
        """简介: ``p[itemprop=description]``."""
        plot = selector.css('p[itemprop="description"]::text').get()
        if plot is None:
            return None
        text = " ".join(plot.split())
        return text or None

    @staticmethod
    def _poster(selector: Selector, site_id: str) -> str | None:
        """封面: 播放器用的横版图 ``/moviepages/<ID>/images/l_l.jpg``."""
        poster = selector.css('meta[property="og:image"]::attr(content)').get()
        if poster:
            return poster.strip() or None
        return f"https://www.caribbeancom.com/moviepages/{site_id}/images/l_l.jpg"

    @staticmethod
    def _gallery(selector: Selector) -> list[str]:
        """剧照: ``a.gallery-item`` 的 ``href`` (站内相对地址)."""
        urls: list[str] = []
        for link in selector.css("a.gallery-item::attr(href)").getall():
            href = link.strip()
            if href:
                urls.append(f"https://www.caribbeancom.com{href}")
        return urls

    def _studio_or_default(self) -> str | None:
        """片商: 配置里的覆写值优先, 否则取站内频道名."""
        if self._config.studio:
            return self._config.studio
        return None


def site_id_of(number: str) -> str | None:
    """入参 → 站内影片 ID; 不是站内 ID 形态时返回 None.

    剥除站外索引写法的前缀 (``caribbeancom-120916-001`` / ``caribbeancom_120916-001``),
    与内置 airav / iqqtv 源同一先例; 分隔符与序号段位数按站内写法归一.
    """
    text = number.strip()
    if not text:
        return None
    folded = text.casefold()
    if folded.startswith(_SOURCE_LABEL):
        rest = text[len(_SOURCE_LABEL) :]
        if rest[:1] in ("_", "-"):
            rest = rest[1:]
        elif not rest[:1].isdigit():
            return None
        text = rest
    if not _ID_RE.fullmatch(text):
        return None
    date_part, seq_part = text.split("-", 1) if "-" in text else text.split("_", 1)
    separator = "-" if "-" in text else "_"
    return f"{date_part}{separator}{seq_part.zfill(3)}"


class Plugin(FilmSourcePlugin):
    """カリビアンコム来源插件."""

    config_model: ClassVar[type[BaseModel]] = CaribConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="carib.caribbeancom",
            name="カリビアンコム",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"uncensored", "amateur"}),
            urls=("https://www.caribbeancom.com",),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return CaribProvider(context, CaribConfig.model_validate(config))
