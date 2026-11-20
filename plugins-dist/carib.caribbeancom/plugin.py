"""カリビアンコム (caribbeancom.com) 影片元数据来源.

站内形态: 条目按**影片 ID** 组织, 详情页地址即 ``/moviepages/<影片 ID>/index.html``.
影片 ID 形如 ``120916-001`` (六位日期段 + 分隔符 + 三位序号段), 同一批兄弟频道
(天然むすめ / ムラムラ / パコパコママ) 用下划线写法 (``101526_01``).
序号段位数站内不固定 (两位 / 三位都有), 分隔符与位数都按入参原样保留.

页脚形态: 详情页的规格表逐行列出「出演 / 再生時間 / シリーズ / タグ」;
兄弟频道的页面多一行「配信日」; 片名在 ``h1[itemprop=name]``, 简介在
``p[itemprop=description]``; 剧照在 ``a.gallery-item`` 的 ``href``
(``/moviepages/<ID>/images/l/NNN.jpg``), 播放器的封面地址在页面脚本里写成
``/moviepages/<ID>/images/l_l.jpg``.

编号前缀: 站外索引站把来源名写在番号前 (``caribbeancom-120916-001``), 比对与取值前
先剥除 —— 与内置 airav / iqqtv 源同一先例.

编码: 站点响应是 EUC-JP, 取页时显式按该编码解码; 否则片名与演员名全是乱码.
"""

from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import quote

from parsel import Selector
from pydantic import BaseModel, ConfigDict, Field

from amane.plugin import (
    FailureReason,
    FetchOptions,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    RequestError,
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
#: 页面脚本里写着的频道域名与封面文件名 (兄弟频道的封面地址用它拼):
#: ``"site_name":"10musume.com"`` / ``"image_name":"str.jpg"``.
_CHANNEL_HOST_RE = re.compile(r'"site_name"\s*:\s*"(?P<host>[a-z0-9.]+)"')
_CHANNEL_IMAGE_RE = re.compile(r'"image_name"\s*:\s*"(?P<name>[\w.]+)"')
#: 站内没有该条目时的页面标记.
_MISSING_MARKERS = ("404 NOT FOUND", "ページが見つかりません")
#: 播放时间写法 ``HH:MM:SS``.
_DURATION_RE = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2}):(?P<s>\d{2})$")
#: schema.org 的 ``duration`` 属性是 ISO 8601 时长; 站点给的是**无 ``P`` 前缀**的形态
#: (``T00H17M50S``), 标准的 ``PT17M50S`` 形态一并接受.
_ISO_DURATION_RE = re.compile(r"^(?:P(?:(?P<days>\d+)D)?)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?)?$")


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

    channels: tuple[str, ...] = Field(
        default=("10musume", "mura", "paco"),
        min_length=1,
    )
    """兄弟频道名 (列表页路径段). 主站检索覆盖不到兄弟频道条目, 检索会逐个翻它们的列表页.

    站内的路径段与频道名不同 (天然むすめ → ``10musume``、ムラムラ → ``mura``、
    パコパコママ → ``paco``), 取自列表页里的链接.
    """

    channel_list_pages: int = Field(default=3, ge=1, le=20)
    """每个兄弟频道翻多少页列表页. 频道条目按发布日期倒序, 近期条目在第一页."""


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
        """按检索词逐个检索; 结果条目的影片 ID 与入参同一部才算命中.

        主站检索覆盖不到兄弟频道条目 —— 实测 ``/search/?q=<兄弟频道 ID>`` 返回的
        全是主频道结果, 兄弟频道条目只在各频道的列表页里. 因此主站检索未命中时
        改走兄弟频道列表页.
        """
        for term in self._search_terms(site_id):
            html = await self._get(self._search_url(term))
            if html is None:
                continue
            for href, entry_id in self._entries(html)[: self._config.result_limit]:
                if entry_id == site_id:
                    return href
        return await self._search_channel_lists(site_id)

    async def _search_channel_lists(self, site_id: str) -> str | None:
        """兄弟频道列表页检索.

        兄弟频道（天然むすめ / ムラムラ / パコパコママ 等）在主域名下有各自的列表页
        ``/listpages/<频道>/all<N>.htm``; 条目地址与主频道同形态
        （``/moviepages/<ID>/index.html``）.

        配错的频道路径段会拿到 404 —— 跳过该频道继续翻下一个, 不因此中止整个检索.
        """
        for channel in self._config.channels:
            for page in range(1, self._config.channel_list_pages + 1):
                html = await self._get(self._channel_list_url(channel, page))
                if html is None:
                    break
                for href, entry_id in self._entries(html):
                    if entry_id == site_id:
                        return href
        return None

    def _channel_list_url(self, channel: str, page: int) -> str:
        return f"{self._base_url}/listpages/{quote(channel)}/all{page}.htm"

    def _search_terms(self, site_id: str) -> tuple[str, ...]:
        """检索词: 站内写法在前, 入参原样随后.

        站内影片 ID 的分隔符与序号段位数都按入参原样保留 —— 兄弟频道的序号段本就两位,
        补足三位会落到另一部 (或不存在的) 片上, 因此不做位数改写.
        """
        terms = [site_id]
        if "-" in site_id:
            terms.append(site_id.replace("-", "_"))
        return tuple(dict.fromkeys(term for term in terms if term))[: self._config.search_variants]

    def _search_url(self, term: str) -> str:
        return f"{self._base_url}/search/?q={quote(term)}"

    async def _get(self, url: str) -> str | None:
        """取页面正文; cookie 由站点配置逐请求显式传参.

        站内对不存在的地址 (如配错的频道路径段) 返回 HTTP 404 —— 宿主对 4xx 抛
        ``RequestError`` 且不把响应体交给插件, 所以这里把 404 归一为 None; 其余状态码
        照常冒泡.
        """
        site_config = self._context.site_config
        cookies = dict(site_config.cookie) if site_config and site_config.cookie else None
        try:
            return await self._context.http_client.get_html(url, cookies=cookies, encoding="euc_jp")
        except RequestError as exc:
            if exc.http_status == 404:
                return None
            raise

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
        if html is None:
            return None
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
        """配信日: 规格表「配信日」一行的 ``span[itemprop=uploadDate]`` 文本 (``2026/10/15`` 形态).

        只有兄弟频道 (天然むすめ / ムラムラ / パコパコママ) 的页面带这一行; 主频道的详情页
        没有任何日期字段, 此时返回 None (宿主按缺字段处理).
        """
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
        """封面: 按频道分两种形态.

        主频道 (カリビアンコム) 的封面是 ``/moviepages/<ID>/images/l_l.jpg``; 兄弟频道
        (天然むすめ / ムラムラ / パコパコママ) 的页面没有这个地址, 封面在各自频道站点的
        ``/assets/sample/<ID>/<文件名>`` —— 频道域名与文件名写在页面脚本的 ``site_name`` /
        ``image_name`` 里 (各频道文件名不同: ``str.jpg`` / ``l_hd.jpg``).
        站内详情页**没有** ``og:image``.
        """
        text = selector.get()
        channel = _CHANNEL_HOST_RE.search(text)
        if channel is not None:
            image = _CHANNEL_IMAGE_RE.search(text)
            name = image.group("name") if image is not None else "str.jpg"
            return f"https://www.{channel.group('host')}/assets/sample/{site_id}/{name}"
        return f"https://www.caribbeancom.com/moviepages/{site_id}/images/l_l.jpg"

    @staticmethod
    def _gallery(selector: Selector) -> list[str]:
        """剧照: ``a.gallery-item`` 的 ``href`` (站内相对地址).

        页面里部分剧照链接带 ``/member/`` 前缀（会员区路径），该前缀指向登录页 ——
        实测 ``/member/moviepages/<ID>/images/l/001.jpg`` 跳 302 到登录页而非图片，
        去掉前缀的 ``/moviepages/<ID>/images/l/001.jpg`` 直接 200 返回 JPEG。
        因此剥掉 ``/member/`` 前缀再拼绝对地址.
        """
        urls: list[str] = []
        for link in selector.css("a.gallery-item::attr(href)").getall():
            href = link.strip()
            if not href:
                continue
            if href.startswith("/member/"):
                href = href[len("/member") :]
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
    与内置 airav / iqqtv 源同一先例; 分隔符与序号段位数按入参原样保留 —— 站内 ID 的序号段
    位数不固定 (兄弟频道两位 ``101526_01``, 主频道三位 ``120916-001``), 补足位数得到的是
    不存在的 ID.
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
    return text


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
