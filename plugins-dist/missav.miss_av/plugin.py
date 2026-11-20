"""MissAV (missav.fans / missav.media) 影片元数据来源.

站内形态: 详情页地址是 ``/{语种}/{番号}``, 检索页是 ``/{语种}/search/{番号}``.
语种前缀 (``zh`` / ``cn`` / ``ja`` / ``en`` / ``de`` / ``ko`` / ``ms`` …) 决定页面文案语言,
条目数据本身与语种无关 —— 番号、演员、类型、片商在所有语种下取值相同.

因此字段取值不靠本地化的标签名 (「番號」「品番」「Code」各语种不同), 而靠**结构**:

- 规格表每一行是 ``<div class="text-secondary">`` 容器, 首个子 ``<span>`` 是本地化标签;
  容器内的链接路径段 (``/actresses/`` / ``/actors/`` / ``/genres/`` / ``/makers/`` /
  ``/directors/`` / ``/labels/``) 不随语种变化 —— 路径段就是字段的稳定标识.
- 番号取 ``og:title`` 的首段 (各语种一致, 且是站内大写写法).
- 片名取 ``og:title`` 首段之后的部分 (随语种变化, 即该语种下的片名); 日文原题取规格表里
  **不带链接**的那一行 —— 演员/类型/片商/导演/标签行都带链接, 片名行没有.
- 发行日取 ``<time datetime=…>``, 时长取 ``og:video:duration`` (秒).

站内没有该条目时下发 404 页, 其数字标题 ``404`` 不随语种变化 (旁边的文字才随语种变) ——
据此判为未命中, 不依赖本地化的「找不到頁面」字样.

详情页的 ``og:url`` 指向 ``/dm83/{番号}`` 这类**带数字段**的地址, 与实际可访问的
``/{语种}/{番号}`` 不同 —— 取详情地址时不用它.

检索结果的链接是站内条目地址 (``https://missav.fans/ssis-276``), ``alt`` 给出条目 slug;
slug 与番号的差别只在后缀 (``-uncensored-leak`` / ``-english-subtitle``), 因此命中判定
以详情页规格表里的番号为准.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import ClassVar, Final
from urllib.parse import quote

from parsel import Selector
from pydantic import BaseModel, ConfigDict, Field, field_validator

from amane.plugin import (
    ActorGender,
    FailureReason,
    FetchOptions,
    FilmActor,
    FilmSourcePlugin,
    FilmSourceProvider,
    Language,
    MediaMetadata,
    PluginContext,
    RequestError,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    SourceTrait,
)

#: 宿主语种 → 站内语种前缀. 与内置 avsox / iqqtv 同一形态: 聚合按 (来源, 语种) 展开取节点.
_LANG_PREFIX: Final[dict[Language, str]] = {
    Language.ZH_CN: "cn",
    Language.ZH_TW: "zh",
    Language.JP: "ja",
    Language.EN: "en",
}
#: 站内支持的语种前缀 (页面脚本里的 supportedLocales). 繁体中文内容最多, 是缺省语种.
_LOCALES: Final[tuple[str, ...]] = (
    "cn",
    "en",
    "ja",
    "ko",
    "ms",
    "th",
    "de",
    "fr",
    "vi",
    "id",
    "fil",
    "pt",
    "zh",
)
#: 宿主没有对应语种时的缺省前缀 (繁体中文是站点内容最多的语种).
_DEFAULT_LOCALE: Final = "zh"

#: 规格表里各字段对应的**链接路径段** —— 路径段不随语种变化, 是字段的稳定标识.
_ACTRESS_PATH: Final = "actresses"
_ACTOR_PATH: Final = "actors"
_GENRE_PATH: Final = "genres"
_MAKER_PATH: Final = "makers"
_DIRECTOR_PATH: Final = "directors"
_LABEL_PATH: Final = "labels"
#: 系列行的链接路径段 (站内与片商同名系列才出现).
_SERIES_PATH: Final = "series"

#: 详情页链接里的路径段 (可能带语种前缀, 如 ``/zh/actresses/…``).
_DETAIL_PATH_RE: Final = re.compile(r"^https?://[^/]+/(?:[a-z]{2}/)?(?P<kind>[a-z\-]+)/")
#: 站内番号形态: 字母段全大写, 与数字段以 ``-`` 或 ``_`` 分隔.
#: 实测形态: ``SSIS-276`` / ``PONDO-102026_001`` / ``FC2-PPV-5006733`` / ``HEYZO-1234``.
_NUMBER_RE: Final = re.compile(r"^(?:[A-Z][A-Z0-9]*|[0-9]+)(?:[-_][A-Z0-9]+)*$")
#: 番号里至少要有一个数字 —— 站内番号都是字母段 + 数字段 (纯字母的不是番号).
_HAS_DIGIT_RE: Final = re.compile(r"\d")
#: 日期式番号 (``041218-01``) 的首段是数字, 必须带分隔符才与普通番号区分得开.
_SEPARATOR_RE: Final = re.compile(r"[-_]")
#: 站内用 **200** 返回 404 页时的页面标记, 其数字标题 ``404`` 不随语种变化 (旁边的文字才随语种变).
#: 与 HTTP 404 状态码是两条路径: 后者由 _get 捕获 RequestError 归一.
_MISSING_MARKER: Final = ">404<"
#: 规格表每行的首个 ``<span>`` 是本地化标签, 取值在它之后.
_LABEL_SPAN_RE: Final = re.compile(r"<span>.*?</span>", re.DOTALL)
#: 条目 slug 的非番号后缀 (站内给同一部片的其它版本).
_SLUG_SUFFIXES: Final[frozenset[str]] = frozenset({"uncensored-leak", "english-subtitle", "chinese-subtitle"})
#: slug 的番号部分形态 (小写写法).
_SLUG_RE: Final = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class _Row:
    """规格表的一行: 链接路径段集合 + 纯文本取值 + 链接取值."""

    kinds: tuple[str, ...]
    plain: str
    links: list[str]
    dated: bool = False
    """该行取值来自 ``<time>`` (发行日行) —— 纯文本行里据此排除发行日."""


class MissavConfig(BaseModel):
    """MissAV 插件的站点个性化参数.

    cookie / 代理 / 浏览器渲染不在这里 —— 它们走 ``scraping.site_config.<插件 id>``.
    """

    model_config = ConfigDict(extra="forbid")

    result_limit: int = Field(default=20, ge=1, le=50)
    """单次检索最多读取的结果条目数."""

    use_search: bool = Field(default=True)
    """是否先走检索页再取详情.

    关掉后直接按 ``/{语种}/{番号}`` 拼详情地址 —— 少一次请求, 但站内没有该条目时
    只能靠 404 页判定, 且拿不到「流出版」等同番号的兄弟条目.
    """

    locale: str = Field(default=_DEFAULT_LOCALE)
    """缺省语种前缀 (宿主未指定语种时用).

    取值是站内语种名 (``zh`` / ``cn`` / ``ja`` / ``en`` / ``de`` / ``ko`` / ``ms``).
    聚合按 (来源, 语种) 展开取节点时, 指定语种优先于本项.
    """

    @field_validator("locale")
    @classmethod
    def _known_locale(cls, value: str) -> str:
        if value not in _LOCALES:
            raise ValueError(f"locale must be one of {', '.join(_LOCALES)}")
        return value


class MissavProvider(FilmSourceProvider):
    """MissAV 来源的检索与详情解析."""

    def __init__(self, context: PluginContext, config: MissavConfig) -> None:
        self._context = context
        self._config = config
        site_config = context.site_config
        configured = site_config.base_url.strip() if site_config and site_config.base_url else ""
        self._base_url = (configured or "https://missav.fans").rstrip("/")

    # -- 检索 ---------------------------------------------------------------

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        """检索命中则取详情; 未命中返回 None, 详情结构不可解析抛 SourceError."""
        number = canonical_number(query.number)
        if number is None:
            return None
        locale = self._locale(options)
        if not self._config.use_search:
            return await self._scrape(self._detail_url(locale, number), number)
        url = await self._search(locale, number)
        if url is None:
            return None
        return await self._scrape(url, number)

    def _locale(self, options: FetchOptions | None) -> str:
        """语种前缀: 宿主指定的语种优先, 否则用配置的缺省语种."""
        language = options.language if options else None
        if language is None:
            return self._config.locale
        return _LANG_PREFIX.get(language, self._config.locale)

    async def _search(self, locale: str, number: str) -> str | None:
        """检索页取条目地址; 结果 slug 与入参同番号才算命中."""
        html = await self._get(self._search_url(locale, number))
        if html is None:
            return None
        for href, slug in self._entries(html)[: self._config.result_limit]:
            if self._slug_matches(slug, number):
                return href
        return None

    def _search_url(self, locale: str, number: str) -> str:
        return f"{self._base_url}/{locale}/search/{quote(number)}"

    def _detail_url(self, locale: str, number: str) -> str:
        return f"{self._base_url}/{locale}/{quote(number)}"

    async def _get(self, url: str) -> str | None:
        """取页面正文; cookie 由站点配置逐请求显式传参.

        站内没有该条目时下发的是 HTTP 404 —— 宿主对 404 抛 RequestError 且不把响应体
        交给插件, 所以这里把 404 归一为 None (未命中); 其余状态码照常冒泡.
        """
        site_config = self._context.site_config
        cookies = dict(site_config.cookie) if site_config and site_config.cookie else None
        try:
            return await self._context.http_client.get_html(url, cookies=cookies)
        except RequestError as exc:
            if exc.http_status == 404:
                return None
            raise

    def _entries(self, html: str) -> list[tuple[str, str]]:
        """检索结果里的 (详情页地址, 条目 slug)."""
        selector = Selector(text=html)
        entries: list[tuple[str, str]] = []
        for link in selector.css("a[alt][href]"):
            href = link.attrib.get("href", "").strip()
            alt = link.attrib.get("alt", "").strip()
            if not href or not alt:
                continue
            if "/search/" in href:
                continue
            entries.append((href, alt))
        return entries

    def _slug_matches(self, slug: str, number: str) -> bool:
        """条目 slug 与入参是否同一部.

        slug 是番号的小写写法加可选后缀 (``ssis-276-uncensored-leak``); 后缀是站内给同一
        部片的其它版本, 不改变番号本身. 去掉后缀后若不是番号形态, 再按原样比一次 ——
        站内番号本身可能以这些词结尾.
        """
        stem = slug
        for suffix in _SLUG_SUFFIXES:
            if stem.endswith(f"-{suffix}"):
                candidate = stem[: -len(suffix) - 1]
                if _SLUG_RE.fullmatch(candidate):
                    stem = candidate
                break
        return same_number(stem, number)

    # -- 详情 ---------------------------------------------------------------

    async def _scrape(self, url: str, number: str) -> MediaMetadata | None:
        """取详情页并解析; 站内没有该条目返 None, 结构不可解析抛 SourceError."""
        html = await self._get(url)
        if html is None:
            return None
        entry = self.detail_entry(html, url)
        if entry is None:
            return None
        if entry.number and not same_number(entry.number, number):
            return None
        return entry

    def detail_entry(self, html: str, url: str) -> MediaMetadata | None:
        """解析详情页; 返回 None 表示站内没有该条目.

        结构不可解析时抛 ``SourceError`` —— 与「站内没有该条目」是两种后果, 不合并.
        """
        if _MISSING_MARKER in html:
            # 站内没有该条目时下发的是 404 页.
            return None
        selector = Selector(text=html)
        rows = self._rows(selector)
        og_title = self._og_title(selector)
        if og_title is None:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页缺少 og:title")
        number, localized = split_og_title(og_title)
        if not localized:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页 og:title 不含片名")

        original_title = self._original_title(rows)
        # 站点不并列多语简介, 日文原简介无从取得 —— 宁缺勿猜, 不声明.
        original_title_value, _original_plot_value, field_languages = _japanese_originals(original_title, None)

        actresses = self._names(rows, _ACTRESS_PATH)
        actors = self._names(rows, _ACTOR_PATH)
        genres = self._names(rows, _GENRE_PATH)
        maker = self._names(rows, _MAKER_PATH)
        directors = self._names(rows, _DIRECTOR_PATH)
        labels = self._names(rows, _LABEL_PATH)
        series = self._names(rows, _SERIES_PATH)

        return MediaMetadata(
            number=number or "",
            title=localized,
            original_title=original_title_value,
            actors=self._actors(actresses, actors),
            studio=maker[0] if maker else None,
            publisher=labels[0] if labels else None,
            release=self._release(selector),
            runtime=self._runtime(selector),
            tags=genres,
            series=series[0] if series else None,
            plot=self._plot(selector),
            field_languages=field_languages,
            directors=directors,
            poster_urls=self._poster(selector),
            source_url=url,
        )

    # -- 规格表 -------------------------------------------------------------

    @staticmethod
    def _rows(selector: Selector) -> list[_Row]:
        """规格表的每一行: 链接路径段集合 + 纯文本取值 + 链接取值.

        每行的结构是 ``<span>本地化标签</span>`` 后跟取值 —— 取值要么是 ``span.font-medium``
        里的纯文本 (片名 / 番号 / 发行日), 要么是若干链接 (演员 / 类型 / 片商 / 导演 / 标签).
        标签随语种变化, 链接路径段不变, 后者才是字段标识.
        """
        rows: list[_Row] = []
        for row in selector.css("div.text-secondary"):
            label = row.css("span::text").get()
            if label is None:
                continue
            body = row.get()
            # 去掉首个 <span> (本地化标签), 余下的才是取值.
            match = _LABEL_SPAN_RE.search(body)
            value = Selector(text=body[: match.start()] + body[match.end() :] if match else body)
            kinds: list[str] = []
            for href in value.css("a::attr(href)").getall():
                found = _DETAIL_PATH_RE.match(href)
                if found is not None:
                    kinds.append(found.group("kind"))
            plain = " ".join(part.strip() for part in value.css("span.font-medium::text").getall() if part.strip())
            links = [" ".join(part.split()) for part in value.css("a::text").getall()]
            rows.append(_Row(kinds=tuple(kinds), plain=plain, links=links, dated=bool(value.css("time"))))
        return rows

    @staticmethod
    def _names(rows: list[_Row], kind: str) -> list[str]:
        """规格表里指向 ``kind`` 路径段的那些名字 (跨行合并, 去重保序)."""
        names: list[str] = []
        for row in rows:
            if kind not in row.kinds:
                continue
            for name in row.links:
                if name and name not in names:
                    names.append(name)
        return names

    @staticmethod
    def _original_title(rows: list[_Row]) -> str | None:
        """日文原题: 规格表里唯一**不带链接**且不是番号/发行日的那一行.

        演员/类型/片商/导演/标签行都带链接, 片名行没有; 发行日行的取值在 ``<time>`` 里,
        番号行的取值本身就是番号形态 —— 各语种下剩下的那一行都是日文原题.
        """
        for row in rows:
            if row.kinds or row.dated or not row.plain:
                continue
            if _NUMBER_RE.fullmatch(row.plain.upper()):
                continue
            return row.plain
        return None

    @staticmethod
    def _og_title(selector: Selector) -> str | None:
        """``og:title`` 的取值 (各语种一致地以番号开头)."""
        value = selector.css('meta[property="og:title"]::attr(content)').get()
        if value is None:
            return None
        return value.strip() or None

    @staticmethod
    def _plot(selector: Selector) -> str | None:
        """简介: ``og:description`` (随语种变化)."""
        value = selector.css('meta[property="og:description"]::attr(content)').get()
        if value is None:
            return None
        text = " ".join(value.split())
        return text or None

    @staticmethod
    def _release(selector: Selector) -> str | None:
        """发行日: ``<time datetime=…>`` 的日期部分 (``2021-12-24``)."""
        value = selector.css("time::attr(datetime)").get()
        if value is None:
            return None
        text = value.strip()
        return text[:10] if len(text) >= 10 else None

    @staticmethod
    def _runtime(selector: Selector) -> int | None:
        """时长: ``og:video:duration`` 以秒计, 换算成**分钟** (与宿主 runtime 口径一致)."""
        value = selector.css('meta[property="og:video:duration"]::attr(content)').get()
        if value is None:
            return None
        try:
            seconds = int(value.strip())
        except ValueError:
            return None
        if seconds <= 0:
            return None
        return seconds // 60

    @staticmethod
    def _poster(selector: Selector) -> list[str]:
        """封面: ``og:image`` (横版图, 站内只此一张)."""
        value = selector.css('meta[property="og:image"]::attr(content)').get()
        if value is None:
            return []
        poster = value.strip()
        return [poster] if poster else []

    @staticmethod
    def _actors(actresses: list[str], actors: list[str]) -> list[FilmActor]:
        """出演者: 女优栏与男优栏分列, 性别由所在栏确定."""
        return [
            *(FilmActor(name=name, gender=ActorGender.FEMALE) for name in actresses),
            *(FilmActor(name=name, gender=ActorGender.MALE) for name in actors),
        ]


def _japanese_originals(title: str | None, plot: str | None) -> tuple[str | None, str | None, dict[str, str] | None]:
    """日文原文字段的三元组: (original_title, original_plot, field_languages).

    原文采用传入值的净形; 仅对给出的字段声明 ``jp``, 未给出的不声明 —— 聚合层让后续来源补位.
    """
    original_title = (title or "").strip() or None
    original_plot = (plot or "").strip() or None
    languages: dict[str, str] = {}
    if original_title:
        languages["original_title"] = Language.JP
    if original_plot:
        languages["original_plot"] = Language.JP
    return original_title, original_plot, languages or None


def split_og_title(value: str) -> tuple[str | None, str]:
    """``og:title`` → (番号, 片名).

    ``og:title`` 是「番号 + 片名」两段, 各语种一致; 首段是站内大写写法的番号.
    """
    text = " ".join(value.split())
    if not text:
        return None, ""
    head, _, rest = text.partition(" ")
    if not rest:
        return None, ""
    return (head if _NUMBER_RE.fullmatch(head) else None), rest


def canonical_number(number: str) -> str | None:
    """入参 → 站内番号; 不是站内番号形态时返回 None.

    站内番号无站名前缀, 字母段全大写, 至少含一个数字 (``SSIS-276`` / ``PONDO-102026_001``).
    入参的大小写差异按站内写法归一; 分隔符差异 (``ssis276`` 与 ``ssis-276`` 指同一部)
    在**比较**时忽略, 归一值本身保留入参的分隔符.
    """
    text = number.strip()
    if not text:
        return None
    upper = text.upper()
    if not _NUMBER_RE.fullmatch(upper) or not _HAS_DIGIT_RE.search(upper):
        return None
    if upper[0].isdigit() and not _SEPARATOR_RE.search(upper):
        # 纯数字不是番号 (日期式番号形如 ``041218-01``, 必带分隔符).
        return None
    return upper


def same_number(found: str, number: str) -> bool:
    """两个番号是否同一部: 归一后比较.

    比较时忽略分隔符 —— 站内地址 ``/ssis276`` 与 ``/ssis-276`` 是同一部 (站内自行归一).
    """
    left = canonical_number(found)
    right = canonical_number(number)
    if left is None or right is None:
        return False
    return left.replace("_", "-").replace("-", "") == right.replace("_", "-").replace("-", "")


class Plugin(FilmSourcePlugin):
    """MissAV 来源插件."""

    config_model: ClassVar[type[BaseModel]] = MissavConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="missav.miss_av",
            name="MissAV",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored", "uncensored", "amateur", "fc2", "chinese"}),
            urls=("https://missav.fans", "https://missav.media"),
            traits=frozenset({SourceTrait.MULTI_LANGUAGE}),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return MissavProvider(context, MissavConfig.model_validate(config))
