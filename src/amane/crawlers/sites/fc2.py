import re

from parsel import Selector

from ...enums import SiteName
from ..base import Crawler, CrawlerProfile
from ..models import FetchOptions, MediaMetadata, SearchQuery
from ..parsing import extract_all_texts, extract_text

#: 商品页独有的块. 商品不在售时站点回一个没有该块的「お探しの商品が見つかりませんでした」页 (HTTP 200).
_ARTICLE_BLOCK = '//div[@data-section="userInfo"]'

#: 主图缩略图的宽度段 (``/w276/`` 等). 图床按该段返回缩放图, 同一个文件换段号即换分辨率.
_THUMB_WIDTH_RE = re.compile(r"/w\d+(?:h\d+)?/")


def _poster_candidates(poster_url: str) -> list[str]:
    """主图缩略图 → 大图候选, 原地址留作回退.

    主图是 ``/w276/`` 缩略图; 同一个文件换成 ``/w1920/`` 即取到 1920 宽大图, 实测 w276 到 w1920
    均可取. 非带宽度段的地址原样保留, 不臆造路径.
    """
    if "/contents-thumbnail2.fc2.com/" not in poster_url:
        return [poster_url]
    large = _THUMB_WIDTH_RE.sub("/w1920/", poster_url, count=1)
    if large == poster_url:
        return [poster_url]
    return [large, poster_url]


class FC2Crawler(Crawler):
    @classmethod
    def profile(cls) -> CrawlerProfile:
        return CrawlerProfile(name=SiteName.FC2, base_url="https://adult.contents.fc2.com")

    async def _search(self, query: SearchQuery, options: FetchOptions | None = None) -> str | None:
        """地址由数字商品 ID 直接拼出, 因此取一次商品页确认在售, 不在售按无此番号收尾 (不报来源失败)."""
        clean_number = self._clean_number(query.number)
        if not clean_number:
            return None
        url = f"{self.base_url}/article/{clean_number}/"
        html = Selector(text=await self.client.get_html(url))
        return url if html.xpath(_ARTICLE_BLOCK) else None

    async def _scrape(self, url: str, options: FetchOptions | None = None) -> MediaMetadata | None:
        text = await self.client.get_html(url)
        if not text:
            return None

        html = Selector(text=text)

        number_match = re.search(r"/article/(\d+)", url)
        raw_number = number_match.group(1) if number_match else ""
        number = f"FC2-PPV-{raw_number}"

        # 标题取主图 alt: 标题行里除标题外还有促销角标与站点插的隐藏水印 (1px 白字的内联样式 span).
        title = extract_text(html, '//div[@class="items_article_MainitemThumb"]//img/@alt')
        if not title:
            return None

        sample_images = html.xpath('//ul[@class="items_article_SampleImagesArea"]/li/a/@href').getall()
        sample_images = [self._ensure_https(u) for u in sample_images]
        cover = sample_images[0] if sample_images else None
        extrafanart = sample_images

        poster_raw = extract_text(html, '//div[@class="items_article_MainitemThumb"]/span/img/@src')
        poster_urls = _poster_candidates(self._ensure_https(poster_raw)) if poster_raw else []

        release_raw = extract_text(html, '//div[@class="items_article_softDevice"]/p[contains(text(),"販売日")]/text()')
        release = self._parse_release(release_raw)

        studio = extract_text(html, '//div[@class="items_article_headerInfo"]/ul/li[last()]/a/text()')

        tags = extract_all_texts(html, '//a[@class="tag tagTag"]/text()')

        plot = extract_text(html, '//meta[@name="description"]/@content')

        return MediaMetadata(
            number=number,
            title=title,
            studio=studio or None,
            release=release,
            tags=tags,
            plot=plot or None,
            poster_urls=poster_urls,
            thumb_urls=[cover] if cover else [],
            extrafanart=extrafanart,
            source_url=url,
            external_id=url,
        )

    @staticmethod
    def _clean_number(number: str) -> str:
        cleaned = re.sub(r"(?i)^(FC2-?PPV-?|FC2-?)", "", number)
        cleaned = cleaned.strip("-").strip()
        return cleaned if cleaned.isdigit() else ""

    @staticmethod
    def _ensure_https(url: str) -> str:
        if url.startswith("//"):
            return "https:" + url
        return url

    @staticmethod
    def _parse_release(text: str) -> str | None:
        if not text:
            return None
        match = re.search(r"(\d{4}/\d{1,2}/\d{1,2})", text)
        if match:
            return match.group(1).replace("/", "-")
        return None
