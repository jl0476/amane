"""FC2 官方电子市场的图片候选: poster 用 w1920 大图, 原 w276 缩略图留作回退."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from amane.crawlers.http import HttpClient
from amane.crawlers.sites.fc2 import FC2Crawler, _poster_candidates


@pytest.mark.parametrize(
    ("poster_url", "expected"),
    [
        (
            "https://contents-thumbnail2.fc2.com/w276/storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG",
            [
                "https://contents-thumbnail2.fc2.com/w1920/storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG",
                "https://contents-thumbnail2.fc2.com/w276/storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG",
            ],
        ),
        # 不是带宽度段的 FC2 图床地址时不改写, 只保留原地址.
        (
            "https://storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG",
            ["https://storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG"],
        ),
    ],
)
def test_poster_candidates(poster_url: str, expected: list[str]) -> None:
    assert _poster_candidates(poster_url) == expected


_ARTICLE_HTML = """
<html><body>
<div class="items_article_MainitemThumb">
  <span><img src="//contents-thumbnail2.fc2.com/w276/storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG"
       alt="タイトル"></span>
</div>
<ul class="items_article_SampleImagesArea">
  <li><a href="//contents-thumbnail2.fc2.com/w1280/storage202000.contents.fc2.com/file/377/37657565/1789031544.22.JPG"></a></li>
</ul>
</body></html>
"""


@pytest.mark.asyncio
async def test_scrape_emits_high_res_poster_candidates() -> None:
    web = AsyncMock()
    web.get_text.return_value = _ARTICLE_HTML
    crawler = FC2Crawler(client=HttpClient(web=web))
    meta = await crawler._scrape("https://adult.contents.fc2.com/article/4975112/")
    assert meta is not None
    assert meta.poster_urls == [
        "https://contents-thumbnail2.fc2.com/w1920/storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG",
        "https://contents-thumbnail2.fc2.com/w276/storage201000.contents.fc2.com/file/377/37657565/1789031483.27.JPG",
    ]
