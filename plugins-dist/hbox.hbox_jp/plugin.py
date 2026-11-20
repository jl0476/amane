"""HBOX.JP (hbox.jp) 影片元数据来源.

站内形态: 厂商聚合站 —— 条目按**站内影片 ID** (cid) 组织, 详情页地址是
``/category/<大类>/<子类>/=/cid/<影片 ID>``. 番号是站内的 ``product_number``
(厂商自有品番, 如 ``SDMU-321`` / ``TENN-005``), 与通用 JAV 番号未必一致.

年龄确认门: 站点根路径与检索页 302 跳到 ``/age_check?redirect=<原路径>``.
跳转目标页面是 Next.js 应用壳 (正文只有 spinner), 真正的年龄确认由前端脚本完成:
``age_check`` 页面读到 cookie ``age_check_ok`` 存在且非空即放行 (不校验取值), 否则
停在确认页. 因此插件每个请求都带 ``age_check_ok=true`` cookie —— 值是站点的放行标记,
不涉及账号凭据; 用户自带的 cookie 走 ``scraping.site_config``, 与该标记合并.

User-Agent 必须覆写: 站内对 macOS UA 一律 302 到 ``/home/`` 空壳页 (正文只有 spinner,
没有条目数据), 而宿主请求栈的浏览器指纹 UA 全是 macOS. 插件逐请求显式给出非 macOS UA,
站点配置里的 ``scraping.site_config.<插件 id>.user_agent`` 可覆写.

检索: 站内自由词检索走 ``/search_result/<页>/?q_array[]=<词>``, 检索索引的是
**标题与简介正文**, 不索引数据块里的 ``product_number`` 字段 —— 同一条目数据块写作
``evis00489``、标题写作 ``EVIS-489``, 用后者命中 1 条、用前者命中 0 条. 检索**确实按词
过滤** (``SDMU-321`` 命中 1 条 / ``SDMU`` 2 条 / ``321`` 28 条 / 无此词 0 条), 但能否
按番号命中取决于该番号是否出现在标题文本里: 标题带番号的条目用标题写法 100% 命中,
番号只在数据块字段里的条目检索不到 (我方对 AV 分类首屏逐条全量抽查, 标题与简介里
出现品番的 0 条). 命中判定以详情页读回的 ``product_number`` 为准, 不依赖检索的准确性.

字段取值: 详情页内嵌一段 GTM 数据 (``gtmSetItemList(item_list_name, 0, {...})``),
里面是完整条目对象 —— 品番 / 片名 / 简介 / 演员 / 标签 / 导演 / 系列 / 厂商 /
发行日 / 时长 / 封面 / 剧照. 该结构比 CSS 选择器稳 (页面的可见规格表会缺行:
没有演员的条目就没有「女優」行), 故以它为主, 可见页面只作后备.

未命中: 站内没有该条目时下发 404 页 (``<title>`` 含 ``404 Not Found``), 判据是
标题里的数字, 不随页面语言变化.
"""

from __future__ import annotations

import json
import re
from typing import ClassVar, Final
from urllib.parse import quote

from parsel import Selector
from pydantic import BaseModel, ConfigDict, Field

from amane.plugin import (
    ActorGender,
    FailureReason,
    FetchOptions,
    FilmActor,
    FilmSourcePlugin,
    FilmSourceProvider,
    MediaMetadata,
    PluginContext,
    RequestError,
    SearchQuery,
    SourceCapability,
    SourceDescriptor,
    SourceError,
    SourceTrait,
)

#: 年龄确认门的放行 cookie —— 站点前端脚本读到该 cookie 存在且非空即放行.
_AGE_COOKIE: Final = "age_check_ok"
#: 放行 cookie 的取值 (站点只看它存在且非空, 不校验取值).
_AGE_COOKIE_VALUE: Final = "true"
#: 缺省 User-Agent —— 站内对 macOS UA 一律 302 到空壳页, 宿主指纹 UA 全是 macOS,
#: 故用 Windows UA 兜底; 部署侧可用 ``scraping.site_config.<插件 id>.user_agent`` 覆写.
_DEFAULT_USER_AGENT: Final = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
#: 站内影片 ID: 纯数字 (``/contents/<影片 ID>`` 与详情页地址都用它).
_CONTENT_ID_RE: Final = re.compile(r"^\d+$")
#: 品番的一个分段: 字母段 + 数字段 (``SDMU321`` / ``evis00489`` / ``13gvg``).
_SEGMENT_RE: Final = re.compile(r"^(?P<code>[A-Za-z]+)(?P<digits>\d*)$")
#: DMM 风格的品番 (剥掉 ``h_`` 前缀后): 服务号 + 厂牌字母 + 数字段.
_DMM_NUMBER_RE: Final = re.compile(r"^(?P<svc>\d{3,4})(?P<code>[a-z]{2,5})(?P<digits>\d{2,6})$")
#: 标题里的品番候选: 字母段 + 分隔符 + 数字段 (``EVIS-489`` / ``SDMM-132-01`` / ``MXGS070``).
_TITLE_CODE_RE: Final = re.compile(
    r"(?<![A-Za-z0-9])(?P<code>[A-Za-z]{2,6})[-_]?(?P<digits>\d{2,6})(?:[-_](?P<tail>\d{1,2}))?(?![A-Za-z0-9])"
)
#: 站内用 **200** 返回 404 页时的页面标记 (标题里的数字不随页面语言变化).
#: 与 HTTP 404 状态码是两条路径: 后者由 _get 捕获 RequestError 归一.
_MISSING_MARKER: Final = "404 Not Found"
#: 详情页 GTM 数据块的调用前缀 —— 数据块紧跟其后.
_GTM_CALL: Final = "gtmSetItemList(item_list_name, 0, "


class HboxConfig(BaseModel):
    """HBOX 插件的站点个性化参数.

    cookie / 代理 / 浏览器渲染不在这里 —— 它们走 ``scraping.site_config.<插件 id>``.
    """

    model_config = ConfigDict(extra="forbid")

    result_limit: int = Field(default=20, ge=1, le=50)
    """单次检索最多读取的结果条目数."""

    age_gate_cookie: bool = Field(default=True)
    """是否带上年龄确认门的放行 cookie.

    关掉后插件不做年龄确认处理 —— 站点会 302 到确认页, 拿到的正文不是条目页.
    留给需要手工处理该门的部署环境.
    """

    use_search: bool = Field(default=False)
    """是否先走检索页再取详情.

    缺省关闭: 站点的 ``robots.txt`` 声明 ``Disallow: /search_result/``, 而检索走的正是
    该路径 —— 启用需部署侧明确 opt-in.

    打开后先走检索页再取详情. 关掉则直接按**站内影片 ID** 取详情页
    (``/contents/<影片 ID>``) —— 该地址与栏目无关, 一次请求拿到条目, 不受「品番是否
    出现在可检索文本里」的限制. 但入参得是影片 ID, 不是品番 —— 该开关给部署侧已知
    「番号 → 影片 ID」映射的场景用.
    """


class HboxProvider(FilmSourceProvider):
    """HBOX 来源的检索与详情解析."""

    def __init__(self, context: PluginContext, config: HboxConfig) -> None:
        self._context = context
        self._config = config
        site_config = context.site_config
        configured = site_config.base_url.strip() if site_config and site_config.base_url else ""
        self._base_url = (configured or "https://hbox.jp").rstrip("/")

    # -- 检索 ---------------------------------------------------------------

    async def fetch(self, query: SearchQuery, options: FetchOptions | None = None) -> MediaMetadata | None:
        """检索命中则取详情; 未命中返回 None, 详情结构不可解析抛 SourceError."""
        raw = query.number.strip()
        if not self._config.use_search:
            # 直取详情页时入参得是站内影片 ID.
            if not _CONTENT_ID_RE.fullmatch(raw):
                return None
            return await self._scrape_by_content_id(raw)
        if canonical_number(raw) is None:
            return None
        url = await self._search(raw)
        if url is None:
            return None
        return await self._scrape(url, raw)

    async def _scrape_by_content_id(self, number: str) -> MediaMetadata | None:
        """按站内影片 ID 直取详情页 (``/contents/<影片 ID>``).

        入参是影片 ID (纯数字) 时可用; 其它形态 (品番) 没有对应的影片 ID, 返未命中.
        """
        if not _CONTENT_ID_RE.fullmatch(number):
            return None
        return await self._scrape(f"{self._base_url}/contents/{number}", number)

    async def _search(self, number: str) -> str | None:
        """检索页取条目地址; 结果条目标题含同一品番才算命中.

        检索词用入参原样写法 —— 站内检索匹配的是标题正文, 折叠写法 (``EVIS489``)
        在标题里不存在, 折了反而检索不到.
        """
        html = await self._get(self._search_url(number))
        if html is None:
            return None
        for href, title in self._entries(html)[: self._config.result_limit]:
            if same_number_in(title, number):
                return href
        return None

    def _search_url(self, number: str) -> str:
        return f"{self._base_url}/search_result/1/?q_array%5B%5D={quote(number)}"

    async def _get(self, url: str) -> str | None:
        """取页面正文; cookie 由站点配置逐请求显式传参.

        User-Agent 走站点配置 (``scraping.site_config.<插件 id>.user_agent``), 未配置时
        用缺省值 —— 站内对 macOS UA 一律 302 到空壳页, 而宿主指纹 UA 全是 macOS.

        站内对不存在的影片 ID 返回 HTTP 404 —— 宿主对 4xx 抛 ``RequestError`` 且不把
        响应体交给插件, 所以这里把 404 归一为 None (未命中); 其余状态码照常冒泡.
        """
        site_config = self._context.site_config
        cookies = dict(site_config.cookie) if site_config and site_config.cookie else {}
        if self._config.age_gate_cookie:
            cookies.setdefault(_AGE_COOKIE, _AGE_COOKIE_VALUE)
        user_agent = site_config.user_agent if site_config and site_config.user_agent else _DEFAULT_USER_AGENT
        try:
            return await self._context.http_client.get_html(
                url, cookies=cookies or None, headers={"User-Agent": user_agent}
            )
        except RequestError as exc:
            if exc.http_status == 404:
                return None
            raise

    def _entries(self, html: str) -> list[tuple[str, str]]:
        """检索结果里的 (详情页地址, 条目标题)."""
        selector = Selector(text=html)
        entries: list[tuple[str, str]] = []
        for link in selector.css('a[href*="/cid/"][title]'):
            href = link.attrib.get("href", "").strip()
            title = link.attrib.get("title", "").strip()
            if not href or not title:
                continue
            entries.append((f"{self._base_url}{href}", title))
        return entries

    # -- 详情 ---------------------------------------------------------------

    async def _scrape(self, url: str, number: str) -> MediaMetadata | None:
        """取详情页并解析; 站内没有该条目返 None, 结构不可解析抛 SourceError."""
        html = await self._get(url)
        if html is None:
            return None
        entry = self.detail_entry(html, url)
        if entry is None:
            return None
        site_code = entry.external_id or ""
        # 入参是影片 ID 时不做品番比对 (站内品番与影片 ID 无对应关系可查).
        if site_code and not _CONTENT_ID_RE.fullmatch(number) and not same_number(site_code, number):
            # 拿到的不是同一部 —— 站内品番与入参对不上, 不能静默返回.
            return None
        # 番号报入参的写法 (宿主的聚合层用它做键); 站内品番另存 external_id.
        return entry.model_copy(update={"number": number})

    def detail_entry(self, html: str, url: str) -> MediaMetadata | None:
        """解析详情页; 返回 None 表示站内没有该条目.

        结构不可解析时抛 ``SourceError`` —— 与「站内没有该条目」是两种后果, 不合并.
        """
        if _MISSING_MARKER in html:
            return None
        item = self._item(html)
        if item is None:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页缺少条目数据")
        site_code = str(item.get("product_number") or "").strip()
        title = str(item.get("title") or "").strip()
        if not site_code:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页条目缺番号")
        if not title:
            raise SourceError(FailureReason.PARSE_ERROR, detail="详情页条目缺片名")
        return MediaMetadata(
            number=site_code,
            title=title,
            actors=self._actors(item),
            studio=self._first(item, "label_name"),
            publisher=self._first(item, "maker_name"),
            release=self._release(item),
            runtime=self._runtime(item),
            tags=self._names(item, "tags", "tag_name"),
            series=self._first(item, "series_name"),
            plot=self._plot(item),
            directors=self._names(item, "directors", "director_name"),
            poster_urls=self._poster(item),
            thumb_urls=self._gallery(item),
            external_id=site_code,
            source_url=url,
        )

    def _item(self, html: str) -> dict[str, object] | None:
        """详情页内嵌的条目数据块 (GTM) —— 解析所需的稳定结构."""
        index = html.find(_GTM_CALL)
        if index < 0:
            return None
        start = html.find("{", index)
        if start < 0:
            return None
        depth = 0
        for pos in range(start, len(html)):
            char = html[pos]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        loaded = json.loads(html[start : pos + 1])
                    except json.JSONDecodeError as exc:
                        raise SourceError(FailureReason.PARSE_ERROR, detail="详情页条目数据不是合法 JSON") from exc
                    return loaded if isinstance(loaded, dict) else None
        return None

    @staticmethod
    def _first(item: dict[str, object], key: str) -> str | None:
        """条目里的单个字符串字段."""
        value = item.get(key)
        if not isinstance(value, str):
            return None
        text = value.strip()
        return text or None

    @staticmethod
    def _names(item: dict[str, object], key: str, name_key: str) -> list[str]:
        """条目里的名字列表 (演员 / 标签 / 导演)."""
        raw = item.get(key)
        if not isinstance(raw, list):
            return []
        names: list[str] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            value = entry.get(name_key)
            if not isinstance(value, str):
                continue
            text = value.strip()
            if text and text not in names:
                names.append(text)
        return names

    @staticmethod
    def _actors(item: dict[str, object]) -> list[FilmActor]:
        """出演者: 站内演员栏只有名字, 性别按「女優」语义取女优."""
        raw = item.get("casts")
        if not isinstance(raw, list):
            return []
        actors: list[FilmActor] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            value = entry.get("cast_name")
            if not isinstance(value, str):
                continue
            name = value.strip()
            if name:
                actors.append(FilmActor(name=name, gender=ActorGender.FEMALE))
        return actors

    @staticmethod
    def _release(item: dict[str, object]) -> str | None:
        """发行日: 条目里的 ``release_date`` (ISO 日期)."""
        value = item.get("release_date")
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not text:
            return None
        return text[:10] if len(text) >= 10 else None

    @staticmethod
    def _runtime(item: dict[str, object]) -> int | None:
        """时长: 条目里的 ``screen_time`` (秒), 换算成**分钟** (与宿主 runtime 口径一致)."""
        value = item.get("screen_time")
        if isinstance(value, str) and value.strip().isdigit():
            seconds = int(value.strip())
        elif isinstance(value, int):
            seconds = value
        else:
            return None
        if seconds <= 0:
            return None
        return seconds // 60

    @staticmethod
    def _plot(item: dict[str, object]) -> str | None:
        """简介: 条目里的 ``description``."""
        value = item.get("description")
        if not isinstance(value, str):
            return None
        text = " ".join(value.split())
        return text or None

    @staticmethod
    def _poster(item: dict[str, object]) -> list[str]:
        """封面: 条目里的封面根地址 + 封面文件名."""
        root = item.get("cover_url_root")
        name = item.get("cover_file")
        if not isinstance(root, str) or not isinstance(name, str):
            return []
        if not root.strip() or not name.strip():
            return []
        return [f"https://hbox.jp{root.strip()}/{name.strip()}"]

    @staticmethod
    def _gallery(item: dict[str, object]) -> list[str]:
        """剧照: 条目里的剧照列表 (根地址 + 文件名)."""
        raw = item.get("galleries")
        if not isinstance(raw, list):
            return []
        urls: list[str] = []
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            root = entry.get("image_url_root")
            name = entry.get("image_file")
            if not isinstance(root, str) or not isinstance(name, str):
                continue
            if not root.strip() or not name.strip():
                continue
            url = f"https://hbox.jp{root.strip()}/{name.strip()}"
            if url not in urls:
                urls.append(url)
        return urls


def canonical_number(number: str) -> str | None:
    """入参 → 站内品番的折叠写法; 不是站内品番形态时返回 None.

    站内品番是厂商自有品番, 字母段 + 数字段. 站内写法不统一 —— 有的带连字符
    (``SDMU-321``), 有的不带 (``SDMM070`` / ``evis00489``), 有的带分卷尾段
    (``SDMM-132-01``), 还有 DMM 风格 (``h_910vrtm00141``). 折叠只留**字母段 +
    数字段**: 分隔符、字母段大小写与数字段前导零都不参与比较 —— 站内同一部的
    写法差异只在这几处. 分卷尾段单列 (见 ``number_parts``), 尾段不同即不同条目.
    """
    text = number.strip()
    if not text:
        return None
    parts = number_parts(text)
    if parts is None:
        return None
    return parts[0] + parts[1]


def number_parts(number: str) -> tuple[str, str, str] | None:
    """番号 → (字母段, 数字段, 尾段); 不是番号形态时返回 None.

    尾段是分卷标记 (``SDMM-132-01`` 的 ``01``) —— 站内同一部的各分卷是**不同条目**,
    因此尾段参与比较, 但入参没写尾段时按「同一作品」看待.
    """
    body = number.strip()
    if body.startswith("h_"):
        # DMM 风格: ``h_<服务号><厂牌字母><数字段>`` —— 服务号不是番号的一部分, 剥掉.
        body = body[2:]
        match = _DMM_NUMBER_RE.fullmatch(body)
        if match is None:
            return None
        body = f"{match.group('code')}{match.group('digits')}"
    raw = re.split(r"[-_]", body)
    if not raw or any(not part for part in raw):
        # 分隔符在首/尾或连着出现 —— 不是站内写法.
        return None
    letters = ""
    digits = ""
    tail = ""
    for index, segment in enumerate(raw):
        if segment.isdigit():
            if index == len(raw) - 1 and letters and digits:
                # 末段纯数字是分卷标记 (``SDMM-132-01``) —— 前面已有数字段时才算.
                tail = segment.lstrip("0") or "0"
                continue
            digits += segment
            continue
        match = _SEGMENT_RE.fullmatch(segment)
        if match is None:
            return None
        letters += match.group("code")
        digits += match.group("digits")
    if not letters or not digits:
        return None
    return letters.upper(), digits.lstrip("0") or "0", tail


def same_number(found: str, number: str) -> bool:
    """两个番号是否同一部: 折叠后比较.

    分卷尾段只有一侧写了时按同一部看待 (入参通常只写主番号); 两侧都写且不同则不是同一部.
    """
    left = number_parts(found)
    right = number_parts(number)
    if left is None or right is None:
        return False
    if left[0] != right[0] or left[1] != right[1]:
        return False
    return not (left[2] and right[2] and left[2] != right[2])


def same_number_in(text: str, number: str) -> bool:
    """检索结果标题里是否含同一品番.

    站内检索匹配的是标题与简介正文 —— 品番出现在标题里才会被检索到. 标题里的
    品番写法与数据块里的写法可能不同 (``EVIS-489`` vs ``evis00489``), 因此把标题里
    的每个「字母段 + 数字段」候选都折一遍再比.
    """
    parts = number_parts(number)
    if parts is None:
        return False
    for candidate in _TITLE_CODE_RE.finditer(text):
        found = number_parts(candidate.group(0))
        if found is None:
            continue
        if found[0] != parts[0] or found[1] != parts[1]:
            continue
        if not found[2] or not parts[2] or found[2] == parts[2]:
            return True
    return False


class Plugin(FilmSourcePlugin):
    """HBOX.JP 来源插件."""

    config_model: ClassVar[type[BaseModel]] = HboxConfig

    @classmethod
    def descriptor(cls) -> SourceDescriptor:
        return SourceDescriptor(
            id="hbox.hbox_jp",
            name="HBOX.JP",
            version="0.1.0",
            capabilities=frozenset({SourceCapability.FILM_METADATA}),
            content_types=frozenset({"censored", "amateur"}),
            urls=("https://hbox.jp",),
            traits=frozenset({SourceTrait.MULTI_LANGUAGE}),
        )

    def build(self, context: PluginContext, config: BaseModel) -> FilmSourceProvider:
        return HboxProvider(context, HboxConfig.model_validate(config))
