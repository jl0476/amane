"""AVSubtitles 字幕源: 搜索过滤、下载流程契约与限额/校验异常."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import TYPE_CHECKING, Any, Literal, cast

import pytest

from amane.config import SubtitleSourceConfig
from amane.crawlers.subtitle.avsubtitles import AVSubtitlesSource, _cookie_dict, _search_query
from amane.crawlers.subtitle.models import (
    SubtitleCandidate,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSourceError,
)
from amane.crawlers.subtitle.validator import MAX_SUBTITLE_DOWNLOAD_BYTES, SubtitleValidationError
from amane.net.errors import RequestError

if TYPE_CHECKING:
    from amane.net.http import WebClient

BASE = AVSubtitlesSource.BASE_URL

SEARCH_HTML = """<div class="card"><a href="/movie123/ssis-123">SSIS-123 ...</a><span class="title">[SSIS-123] title</span></div>
<div class="card"><a href="/movie124/ssis-328-123">SSIS-328-123</a></div>"""
MOVIE_HTML = """<div id="subtitles_list"><a href="/movie123/ssis-123/subtitles/zh/9001">zh SRT</a>
<a href="/movie123/ssis-123/subtitles/ja/9002">ja SRT</a><a href="/movie123/ssis-123/subtitles/en/9003">en ASS</a></div>"""
DETAIL_HTML = """<form><input type="hidden" name="subid" value="9001"><input type="hidden" name="revid" value="20260101000000"></form>"""
QUOTA_HTML = "Due to abuse, a download limit has been set temporary. ..."
DOWNLOAD_PAGE_HTML = "<html><body>download page</body></html>"

SRT_TEXT_CRLF = "1\r\n00:00:01,000 --> 00:00:02,000\r\nこんにちは\r\n"
SRT_TEXT_LF = SRT_TEXT_CRLF.replace("\r\n", "\n")
ZIP_MEMBER_NAME = "SSIS-123.srt"

SEARCH_URL = f"{BASE}/search_results.php?search=SSIS-123"
FC2_SEARCH_URL = f"{BASE}/search_results.php?search=FC2-778300"
MOVIE_URL = f"{BASE}/movie123/ssis-123"
DETAIL_URL = f"{BASE}/movie123/ssis-123/subtitles/zh/9001"
PAGE_URL = f"{BASE}/download_page.php?subid=9001&revid=20260101000000"
DOWNLOAD_URL = f"{BASE}/download_sub.php?subid=9001&revid=20260101000000"

_COOKIES = {"PHPSESSID": "x"}


def zip_payload() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(ZIP_MEMBER_NAME, SRT_TEXT_CRLF)
    return buffer.getvalue()


class FakeWeb:
    """按 URL 返回预置文本并记录调用的 ``WebClient`` 替代实现."""

    def __init__(
        self,
        responses: dict[str, str],
        payload: bytes = b"",
        *,
        download_error: Exception | None = None,
        download_ok: bool = True,
    ) -> None:
        self.responses = responses
        self.payload = payload
        self.download_error = download_error
        self.download_ok = download_ok
        self.calls: list[tuple[str, str, str, dict[str, Any]]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(("request", method, url, kwargs))
        if url not in self.responses:
            raise AssertionError(f"未预置响应的请求: {url}")
        return SimpleNamespace(text=self.responses[url], status_code=200, headers={})

    async def download_bounded(self, url: str, dest: Path, **kwargs: Any) -> bool:
        self.calls.append(("download_bounded", url, str(dest), kwargs))
        if self.download_error is not None:
            raise self.download_error
        if not self.download_ok:
            return False
        dest.write_bytes(self.payload)
        return True

    def download_calls(self) -> list[tuple[str, str, str, dict[str, Any]]]:
        return [call for call in self.calls if call[0] == "download_bounded"]


class _RecordingLimiter:
    """记录 ``__aenter__`` 次数的限流器替代实现."""

    def __init__(self) -> None:
        self.entries = 0

    async def __aenter__(self) -> None:
        self.entries += 1

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


def config_for(source_id: str = "avsubtitles", **overrides: Any) -> SubtitleSourceConfig:
    values: dict[str, Any] = {
        "id": source_id,
        "kind": source_id,
        "name": "AVSubtitles",
        "cookie": "PHPSESSID=x",
        "rate_limit": 100.0,
    }
    values.update(overrides)
    return SubtitleSourceConfig(**values)


def make_source(web: FakeWeb, config: SubtitleSourceConfig) -> AVSubtitlesSource:
    return AVSubtitlesSource(cast("WebClient", web), config)


def candidate_for(**ref: str) -> SubtitleCandidate:
    return SubtitleCandidate(
        source_id="avsubtitles",
        language=SubtitleLanguage.ZH,
        origin=SubtitleOrigin.NATIVE_CHINESE,
        ref=ref,
    )


def download_web(payload: bytes = b"", **kwargs: Any) -> FakeWeb:
    return FakeWeb({DETAIL_URL: DETAIL_HTML, PAGE_URL: DOWNLOAD_PAGE_HTML}, payload, **kwargs)


@pytest.mark.parametrize(
    ("cookie", "expected"),
    [
        (None, {}),
        ("", {}),
        ("PHPSESSID=x", {"PHPSESSID": "x"}),
        ("a=1; b=2", {"a": "1", "b": "2"}),
        ("a=1;; ; b=2", {"a": "1", "b": "2"}),
        ("junk; b=2", {"b": "2"}),
        ("=x; b=2", {"b": "2"}),
    ],
)
def test_cookie_dict_parses_segments(cookie: str | None, expected: dict[str, str]) -> None:
    assert _cookie_dict(cookie) == expected


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        ("FC2-PPV-778300", "FC2-778300"),
        ("fc2-ppv-778300", "FC2-778300"),
        ("SSIS-123", "SSIS-123"),
    ],
)
def test_search_query_normalizes_fc2_ppv_prefix(number: str, expected: str) -> None:
    assert _search_query(number) == expected


@pytest.mark.asyncio(loop_scope="function")
async def test_search_filters_exact_number_and_builds_candidates() -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, MOVIE_URL: MOVIE_HTML})
    source = make_source(web, config_for())

    candidates = await source.search("SSIS-123")

    assert [(c.language, c.origin, c.ref["subid"]) for c in candidates] == [
        (SubtitleLanguage.ZH, SubtitleOrigin.NATIVE_CHINESE, "9001"),
        (SubtitleLanguage.JA, SubtitleOrigin.NATIVE_FOREIGN, "9002"),
    ]
    assert [c.ref["movie"] for c in candidates] == ["/movie123/ssis-123", "/movie123/ssis-123"]
    assert [c.ref["lang"] for c in candidates] == ["zh", "ja"]
    assert [c.raw_language for c in candidates] == ["zh", "ja"]
    assert [c.fmt for c in candidates] == ["srt", "srt"]
    assert [c.title for c in candidates] == ["zh SRT", "ja SRT"]
    assert all(c.source_id == "avsubtitles" for c in candidates)
    assert all(c.score is None for c in candidates)
    # SSIS-328-123 卡片被精确过滤, 只请求命中影片的详情页
    assert [call[2] for call in web.calls] == [SEARCH_URL, MOVIE_URL]
    # search 请求带 PHPSESSID cookie, 查询参数保留连字符
    assert web.calls[0] == (
        "request",
        "GET",
        SEARCH_URL,
        {"headers": None, "cookies": _COOKIES, "use_proxy": True, "max_attempts": 1},
    )


@pytest.mark.asyncio(loop_scope="function")
async def test_search_fc2_ppv_query_is_normalized() -> None:
    web = FakeWeb({FC2_SEARCH_URL: ""})
    source = make_source(web, config_for())

    assert await source.search("FC2-PPV-778300") == []
    assert web.calls[0][2] == FC2_SEARCH_URL


@pytest.mark.asyncio(loop_scope="function")
async def test_search_without_exact_match_skips_movie_detail() -> None:
    abc_search_url = f"{BASE}/search_results.php?search=ABC-999"
    web = FakeWeb({abc_search_url: SEARCH_HTML})
    source = make_source(web, config_for())

    assert await source.search("ABC-999") == []
    assert [call[2] for call in web.calls] == [abc_search_url]


@pytest.mark.asyncio(loop_scope="function")
async def test_download_flow_order_referer_cookie_and_zip() -> None:
    web = download_web(payload=zip_payload())
    source = make_source(web, config_for())

    subtitle_file = await source.download(candidate_for(movie="/movie123/ssis-123", lang="zh", subid="9001"))

    assert [call[:2] for call in web.calls] == [
        ("request", "GET"),
        ("request", "GET"),
        ("download_bounded", DOWNLOAD_URL),
    ]
    assert [call[2] for call in web.calls[:2]] == [DETAIL_URL, PAGE_URL]
    assert Path(web.calls[2][2]).name == "payload"
    assert web.calls[0][3] == {"headers": None, "cookies": _COOKIES, "use_proxy": True, "max_attempts": 1}
    assert web.calls[1][3] == {
        "headers": {"Referer": DETAIL_URL},
        "cookies": _COOKIES,
        "use_proxy": True,
        "max_attempts": 1,
    }
    assert web.calls[2][3] == {
        "headers": {"Referer": PAGE_URL},
        "cookies": _COOKIES,
        "use_proxy": True,
        "max_bytes": MAX_SUBTITLE_DOWNLOAD_BYTES,
    }
    # 返回 SubtitleFile.text 是 zip 内 .srt 解码正文, 成员名保留为 name
    assert subtitle_file.name == ZIP_MEMBER_NAME
    assert subtitle_file.text == SRT_TEXT_LF


@pytest.mark.parametrize("quota_where", ["detail", "download_page", "payload"])
@pytest.mark.asyncio(loop_scope="function")
async def test_quota_html_raises_quota_error(quota_where: Literal["detail", "download_page", "payload"]) -> None:
    if quota_where == "payload":
        web = download_web(payload=QUOTA_HTML.encode())
    else:
        responses = {DETAIL_URL: DETAIL_HTML, PAGE_URL: DOWNLOAD_PAGE_HTML}
        responses[DETAIL_URL if quota_where == "detail" else PAGE_URL] = QUOTA_HTML
        web = FakeWeb(responses)
    source = make_source(web, config_for())

    with pytest.raises(SubtitleQuotaExceededError, match="今日匿名下载额度已用完"):
        await source.download(candidate_for(movie="/movie123/ssis-123", lang="zh", subid="9001"))


@pytest.mark.asyncio(loop_scope="function")
async def test_quota_marker_matches_case_insensitively() -> None:
    web = FakeWeb({DETAIL_URL: "DUE TO ABUSE, A DOWNLOAD LIMIT HAS BEEN SET."})
    source = make_source(web, config_for())

    with pytest.raises(SubtitleQuotaExceededError):
        await source.download(candidate_for(movie="/movie123/ssis-123", lang="zh", subid="9001"))


GOOD_REF = {"movie": "/movie123/ssis-123", "lang": "zh", "subid": "9001"}


@pytest.mark.parametrize(
    "ref",
    [
        {**GOOD_REF, "movie": "https://evil.example/x"},
        {**GOOD_REF, "movie": "movie123/ssis-123"},
        {**GOOD_REF, "movie": "/movie123/../ssis-123"},
        {**GOOD_REF, "movie": "/movie123/."},
        {**GOOD_REF, "movie": "/movie123/.."},
        {**GOOD_REF, "movie": "/movie123/%2e%2e"},
        {**GOOD_REF, "movie": "/movie123/a%2fb"},
        {**GOOD_REF, "lang": "ZH"},
        {**GOOD_REF, "subid": "../1"},
        {**GOOD_REF, "subid": "9001x"},
        {**GOOD_REF, "extra": "x"},
        {"movie": "/movie123/ssis-123", "subid": "9001"},
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_download_rejects_foreign_ref(ref: dict[str, str]) -> None:
    web = download_web(payload=zip_payload())
    source = make_source(web, config_for())

    with pytest.raises(SubtitleSourceError):
        await source.download(candidate_for(**ref))
    assert web.calls == []


@pytest.mark.parametrize("missing", ["subid", "revid"])
@pytest.mark.asyncio(loop_scope="function")
async def test_download_missing_form_field_raises(missing: str) -> None:
    html = DETAIL_HTML.replace(f'name="{missing}" ', "")
    web = FakeWeb({DETAIL_URL: html, PAGE_URL: DOWNLOAD_PAGE_HTML})
    source = make_source(web, config_for())

    with pytest.raises(SubtitleSourceError):
        await source.download(candidate_for(**GOOD_REF))
    # 详情页之后无后续请求
    assert [call[2] for call in web.calls] == [DETAIL_URL]


@pytest.mark.asyncio(loop_scope="function")
async def test_download_request_error_propagates_without_retry() -> None:
    error = RequestError(DOWNLOAD_URL)
    web = download_web(payload=zip_payload(), download_error=error)
    source = make_source(web, config_for())

    with pytest.raises(RequestError):
        await source.download(candidate_for(**GOOD_REF))
    assert len(web.download_calls()) == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_download_false_becomes_validation_error_without_retry() -> None:
    web = download_web(download_ok=False)
    source = make_source(web, config_for())

    with pytest.raises(SubtitleValidationError, match="字幕下载失败或超过大小上限"):
        await source.download(candidate_for(**GOOD_REF))
    assert len(web.download_calls()) == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_all_outbound_calls_enter_limiter_and_use_max_attempts_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web = download_web(payload=zip_payload())
    source = make_source(web, config_for(use_proxy=False))
    limiter = _RecordingLimiter()
    monkeypatch.setattr(source, "_limiter", limiter)

    await source.download(candidate_for(**GOOD_REF))

    # 详情页 / 下载页 / 下载各取得一次限流许可
    assert limiter.entries == 3
    request_calls = [call for call in web.calls if call[0] == "request"]
    assert len(request_calls) == 2
    assert all(call[3]["max_attempts"] == 1 for call in request_calls)
    assert web.calls[2][3] == {
        "headers": {"Referer": PAGE_URL},
        "cookies": _COOKIES,
        "use_proxy": False,
        "max_bytes": MAX_SUBTITLE_DOWNLOAD_BYTES,
    }
