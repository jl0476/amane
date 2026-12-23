"""SubtitleCat 字幕源: 精确番号过滤、原轴语言启发式、机翻开关与下载契约."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace, TracebackType
from typing import TYPE_CHECKING, Any, cast

import pytest

from amane.config import SubtitleSourceConfig
from amane.crawlers.subtitle.models import (
    SubtitleCandidate,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleSourceError,
)
from amane.crawlers.subtitle.subtitlecat import SubtitleCatSource
from amane.crawlers.subtitle.validator import MAX_SUBTITLE_DOWNLOAD_BYTES, SubtitleValidationError
from amane.net.errors import RequestError

if TYPE_CHECKING:
    from amane.net.http import WebClient

BASE = SubtitleCatSource.BASE_URL

SEARCH_HTML = """<a href="/subs/f1/SSIS-123.html">SSIS-123.zh-cn(by transub)</a>
<a href="/subs/f2/SSIS-328-123.html">SSIS-328-123.zh-cn(by transub)</a>"""
ITEM_HTML = """<a href="/subs/f1/SSIS-123-orig.srt">original</a>
<a href="/subs/f1/SSIS-123-zh-cn.srt">Chinese</a>
<a href="/subs/f1/SSIS-123-ja.srt">Japanese</a>"""
ITEM_HTML_ORIG_ONLY = '<a href="/subs/f1/SSIS-123-orig.srt">original</a>'

# 真实搜索页: 相对路径 + 文件名 URL 编码含空格; 同页绝对路径并存.
MIDV_SEARCH_HTML = """<a href="subs/559/MIDV-500%20AZER.html">MIDV-500 AZER</a>
<a href="/subs/f1/SSIS-328.html">SSIS-328</a>"""
MIDV_SEARCH_URL = f"{BASE}/index.php?search=MIDV-500"
MIDV_ITEM_URL = f"{BASE}/subs/559/MIDV-500%20AZER.html"
MIDV_ITEM_HTML = """<a href="/subs/559/MIDV-500%20AZER-orig.srt">original</a>
<a href="/subs/857/MIDV-500%20AZER-zh-CN.srt">Chinese</a>"""
MIDV_ORIG_URL = f"{BASE}/subs/559/MIDV-500%20AZER-orig.srt"
MIDV_ZH_CN_URL = f"{BASE}/subs/857/MIDV-500%20AZER-zh-CN.srt"

# 真实条目页: 语言 srt 各用自己的 folder; 原轴仅在 onclick 里.
MULTI_LANG_SEARCH_URL = f"{BASE}/index.php?search=SSIS-328-123"
MULTI_LANG_ITEM_URL = f"{BASE}/subs/603/SSIS-328-123-vi.html"
MULTI_LANG_SEARCH_HTML = '<a href="subs/603/SSIS-328-123-vi.html">SSIS-328-123.vi</a>'
MULTI_LANG_ITEM_HTML = """<a href="/subs/857/SSIS-328-123-vi-zh-CN.srt">Chinese</a>
<a href="/subs/1047/SSIS-328-123-vi-bn.srt">Bengali</a>
<a href="/subs/603/SSIS-328-123-vi-en.srt">English</a>
<a href="/subs/857/SSIS-328-123-vi-zh-TW.srt">Taiwanese</a>
<button onclick="translate_from_server_folder('af', 'SSIS-328-123-vi-orig.srt', '/subs/603/')">Original</button>"""
MULTI_LANG_ORIG_URL = f"{BASE}/subs/603/SSIS-328-123-vi-orig.srt"
MULTI_LANG_ZH_CN_URL = f"{BASE}/subs/857/SSIS-328-123-vi-zh-CN.srt"

# 原轴 onclick-only (无 href) 且文件名含空格/Unicode.
ONCLICK_SEARCH_URL = f"{BASE}/index.php?search=JUC-336"
ONCLICK_ITEM_URL = f"{BASE}/subs/1850/JUC-336_%E8%A2%AB%E5%85%AC%E5%85%AC.html"
ONCLICK_SEARCH_HTML = '<a href="subs/1850/JUC-336_%E8%A2%AB%E5%85%AC%E5%85%AC.html">JUC-336_被公公</a>'
ONCLICK_ONLY_ITEM_HTML = (
    "<button onclick=\"translate_from_server_folder('af', 'JUC-336_被公公-orig.srt', '/subs/1850/')\">Original</button>"
)
ONCLICK_ONLY_ORIG_URL = f"{BASE}/subs/1850/JUC-336_%E8%A2%AB%E5%85%AC%E5%85%AC-orig.srt"
ONCLICK_MERGE_ITEM_HTML = """<a href="/subs/857/JUC-336_%E8%A2%AB%E5%85%AC%E5%85%AC-zh-CN.srt">Chinese</a>
<button onclick="translate_from_server_folder('af', 'JUC-336_被公公-orig.srt', '/subs/1850/')">Original</button>"""
ONCLICK_ZH_CN_URL = f"{BASE}/subs/857/JUC-336_%E8%A2%AB%E5%85%AC%E5%85%AC-zh-CN.srt"

ORIG_SRT_TEXT = "1\n00:00:01,000 --> 00:00:02,000\nこんにちは、世界。\n"
MACHINE_SRT_TEXT = "1\n00:00:01,000 --> 00:00:02,000\n中文译文。\n"
ORIG_PAYLOAD = ORIG_SRT_TEXT.encode("gb18030")
MACHINE_PAYLOAD = MACHINE_SRT_TEXT.encode()

SEARCH_URL = f"{BASE}/index.php?search=SSIS-123"
ABC_SEARCH_URL = f"{BASE}/index.php?search=ABC-999"
ITEM_URL = f"{BASE}/subs/f1/SSIS-123.html"
ORIG_URL = f"{BASE}/subs/f1/SSIS-123-orig.srt"
ZH_CN_URL = f"{BASE}/subs/f1/SSIS-123-zh-cn.srt"
JA_URL = f"{BASE}/subs/f1/SSIS-123-ja.srt"


def call_urls(web: FakeWeb) -> list[str]:
    """按调用类型取 URL 槽位: request 在第 3 位, download_bounded 在第 2 位."""
    return [call[2] if call[0] == "request" else call[1] for call in web.calls]


def srt_payload(body: str) -> bytes:
    """把语言采样正文包装成合法 SRT 载荷."""
    return f"1\n00:00:01,000 --> 00:00:02,000\n{body}\n".encode()


class FakeWeb:
    """按 URL 返回预置文本/字节并记录调用的 ``WebClient`` 替代实现."""

    def __init__(
        self,
        responses: dict[str, str],
        downloads: dict[str, bytes],
        *,
        download_error: Exception | None = None,
        download_ok: bool = True,
    ) -> None:
        self.responses = responses
        self.downloads = downloads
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
        if url not in self.downloads:
            raise AssertionError(f"未预置下载载荷的请求: {url}")
        dest.write_bytes(self.downloads[url])
        return True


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


def config_for(**overrides: Any) -> SubtitleSourceConfig:
    values: dict[str, Any] = {
        "id": "subtitlecat",
        "kind": "subtitlecat",
        "name": "SubtitleCat",
        "rate_limit": 100.0,
    }
    values.update(overrides)
    return SubtitleSourceConfig(**values)


def make_source(web: FakeWeb, config: SubtitleSourceConfig) -> SubtitleCatSource:
    return SubtitleCatSource(cast("WebClient", web), config)


def candidate_for(**ref: str) -> SubtitleCandidate:
    return SubtitleCandidate(
        source_id="subtitlecat",
        language=SubtitleLanguage.JA,
        origin=SubtitleOrigin.NATIVE_FOREIGN,
        ref=ref,
    )


@pytest.mark.asyncio(loop_scope="function")
async def test_search_exact_number_and_orig_language() -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {ORIG_URL: ORIG_PAYLOAD})
    source = make_source(web, config_for())

    candidates = await source.search("SSIS-123")

    # SSIS-328-123 被精确过滤, 只请求命中条目的详情页; 默认不允许机翻 → 只有原轴候选
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.source_id == "subtitlecat"
    assert candidate.language is SubtitleLanguage.JA
    assert candidate.origin is SubtitleOrigin.NATIVE_FOREIGN
    assert candidate.raw_language == "orig"
    assert candidate.fmt == "srt"
    assert candidate.title == "SSIS-123.zh-cn(by transub)"
    assert candidate.ref == {"folder": "f1", "name": "SSIS-123", "lang": "orig"}
    assert [call[0] for call in web.calls] == ["request", "request", "download_bounded"]
    assert call_urls(web) == [SEARCH_URL, ITEM_URL, ORIG_URL]
    assert web.calls[0][3] == {
        "headers": None,
        "cookies": {},
        "use_proxy": True,
        "max_attempts": 1,
    }


@pytest.mark.parametrize(
    "href",
    [
        "/subs/../SSIS-123.html",
        "/subs/./SSIS-123.html",
        "/subs/f1/.hidden.html",
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_search_skips_invalid_item_segments(href: str) -> None:
    """search 与 download 同口径校验 folder/file 段, 拒绝路径逃逸与隐藏段."""
    html = f'<a href="{href}">SSIS-123</a>'
    web = FakeWeb({SEARCH_URL: html}, {})
    source = make_source(web, config_for())

    assert await source.search("SSIS-123") == []
    assert call_urls(web) == [SEARCH_URL]


@pytest.mark.asyncio(loop_scope="function")
async def test_search_without_exact_match_skips_item_page() -> None:
    web = FakeWeb({ABC_SEARCH_URL: SEARCH_HTML}, {})
    source = make_source(web, config_for())

    assert await source.search("ABC-999") == []
    assert call_urls(web) == [ABC_SEARCH_URL]


@pytest.mark.asyncio(loop_scope="function")
async def test_search_machine_candidates_only_when_allowed() -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {ORIG_URL: ORIG_PAYLOAD})
    source = make_source(web, config_for(allow_machine_translated=True))

    candidates = await source.search("SSIS-123")

    assert [(c.language, c.origin, c.raw_language) for c in candidates] == [
        (SubtitleLanguage.JA, SubtitleOrigin.NATIVE_FOREIGN, "orig"),
        (SubtitleLanguage.ZH_CN, SubtitleOrigin.MACHINE, "zh-cn"),
        (SubtitleLanguage.JA, SubtitleOrigin.MACHINE, "ja"),
    ]
    assert [c.ref for c in candidates] == [
        {"folder": "f1", "name": "SSIS-123", "lang": "orig"},
        {"folder": "f1", "name": "SSIS-123", "lang": "zh-cn"},
        {"folder": "f1", "name": "SSIS-123", "lang": "ja"},
    ]
    # 机翻候选不预取载荷, 仍然只下载原轴
    assert call_urls(web) == [SEARCH_URL, ITEM_URL, ORIG_URL]


@pytest.mark.asyncio(loop_scope="function")
async def test_search_skips_orig_candidate_on_validation_error(caplog: pytest.LogCaptureFixture) -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {ORIG_URL: b"<html>not srt</html>"})
    source = make_source(web, config_for(allow_machine_translated=True))

    with caplog.at_level(logging.WARNING):
        candidates = await source.search("SSIS-123")

    # 原轴候选校验失败被跳过并告警, 机翻候选不受影响
    assert [(c.origin, c.raw_language) for c in candidates] == [
        (SubtitleOrigin.MACHINE, "zh-cn"),
        (SubtitleOrigin.MACHINE, "ja"),
    ]
    assert any(record.levelno == logging.WARNING for record in caplog.records)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("こんにちは", SubtitleLanguage.JA),
        ("中文字幕", SubtitleLanguage.ZH),
        ("Hello", SubtitleLanguage.EN),
        ("안녕하세요", SubtitleLanguage.OTHER),
        ("Кириллица", SubtitleLanguage.OTHER),
        # 前 2000 字采样: 假名出现在采样窗口之外不得翻转判定
        ("中" * 2000 + "は", SubtitleLanguage.ZH),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_orig_language_heuristic(body: str, expected: SubtitleLanguage) -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML_ORIG_ONLY}, {ORIG_URL: srt_payload(body)})
    source = make_source(web, config_for())

    candidates = await source.search("SSIS-123")

    assert len(candidates) == 1
    assert candidates[0].language is expected
    # OTHER 不作为原生中文
    assert candidates[0].origin is (
        SubtitleOrigin.NATIVE_CHINESE if expected is SubtitleLanguage.ZH else SubtitleOrigin.NATIVE_FOREIGN
    )


@pytest.mark.parametrize(
    ("lang", "url", "payload", "expected_name", "expected_text"),
    [
        ("orig", ORIG_URL, ORIG_PAYLOAD, "SSIS-123-orig.srt", ORIG_SRT_TEXT),
        ("zh-cn", ZH_CN_URL, MACHINE_PAYLOAD, "SSIS-123-zh-cn.srt", MACHINE_SRT_TEXT),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_download_builds_url_from_ref_and_decodes(
    lang: str,
    url: str,
    payload: bytes,
    expected_name: str,
    expected_text: str,
) -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {url: payload})
    source = make_source(web, config_for())

    subtitle_file = await source.download(candidate_for(folder="f1", name="SSIS-123", lang=lang))

    assert subtitle_file.name == expected_name
    assert subtitle_file.text == expected_text
    assert len(web.calls) == 1
    assert web.calls[0][:2] == ("download_bounded", url)
    assert Path(web.calls[0][2]).name == "payload"
    assert web.calls[0][3] == {
        "headers": None,
        "cookies": {},
        "use_proxy": True,
        "max_bytes": MAX_SUBTITLE_DOWNLOAD_BYTES,
    }


GOOD_REF = {"folder": "f1", "name": "SSIS-123", "lang": "orig"}


@pytest.mark.parametrize(
    "ref",
    [
        {**GOOD_REF, "folder": ".."},
        {**GOOD_REF, "folder": "."},
        {**GOOD_REF, "name": ".."},
        {**GOOD_REF, "name": ".hidden"},
        {**GOOD_REF, "folder": "https://evil.example/a"},
        {**GOOD_REF, "name": "https://evil.example/a"},
        {**GOOD_REF, "folder": "f1/sub"},
        {**GOOD_REF, "lang": "zh_CN"},
        {**GOOD_REF, "lang": "../x"},
        {**GOOD_REF, "lang": "toolong"},
        {**GOOD_REF, "lang": "zh-cn-cn"},
        {**GOOD_REF, "lang": ""},
        {**GOOD_REF, "extra": "x"},
        {"folder": "f1", "name": "SSIS-123"},
        {},
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_download_rejects_invalid_ref(ref: dict[str, str]) -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {ORIG_URL: ORIG_PAYLOAD})
    source = make_source(web, config_for())

    with pytest.raises(SubtitleSourceError):
        await source.download(candidate_for(**ref))
    assert web.calls == []


@pytest.mark.asyncio(loop_scope="function")
async def test_request_error_propagates_and_all_calls_enter_limiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web = FakeWeb(
        {SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML},
        {ORIG_URL: ORIG_PAYLOAD},
        download_error=RequestError(ORIG_URL),
    )
    source = make_source(web, config_for(use_proxy=False))
    limiter = _RecordingLimiter()
    monkeypatch.setattr(source, "_limiter", limiter)

    # search 页 / 条目页 / 原轴 fetch 各取得一次限流许可, RequestError 不被候选跳过逻辑吞掉
    with pytest.raises(RequestError):
        await source.search("SSIS-123")
    assert limiter.entries == 3
    request_calls = [call for call in web.calls if call[0] == "request"]
    assert [call[2] for call in request_calls] == [SEARCH_URL, ITEM_URL]
    assert all(call[3]["max_attempts"] == 1 for call in request_calls)

    # 下载同样不吞 RequestError, 单独取得一次限流许可
    with pytest.raises(RequestError):
        await source.download(candidate_for(**GOOD_REF))
    assert limiter.entries == 4
    assert web.calls[-1][3] == {
        "headers": None,
        "cookies": {},
        "use_proxy": False,
        "max_bytes": MAX_SUBTITLE_DOWNLOAD_BYTES,
    }


@pytest.mark.asyncio(loop_scope="function")
async def test_download_false_becomes_validation_error_without_retry() -> None:
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {ORIG_URL: ORIG_PAYLOAD}, download_ok=False)
    source = make_source(web, config_for())

    with pytest.raises(SubtitleValidationError, match="字幕下载失败或超过大小上限"):
        await source.download(candidate_for(**GOOD_REF))
    assert len(web.calls) == 1


@pytest.mark.asyncio(loop_scope="function")
async def test_search_relative_link_with_space_encoded_name() -> None:
    """真实搜索页的相对路径与 %20 名称: 候选名解码为含空格, 详情页与下载 URL 重新编码."""
    web = FakeWeb(
        {MIDV_SEARCH_URL: MIDV_SEARCH_HTML, MIDV_ITEM_URL: MIDV_ITEM_HTML},
        {MIDV_ORIG_URL: ORIG_PAYLOAD, MIDV_ZH_CN_URL: MACHINE_PAYLOAD},
    )
    source = make_source(web, config_for(allow_machine_translated=True))

    candidates = await source.search("MIDV-500")

    assert [(c.origin, c.raw_language, c.ref) for c in candidates] == [
        (
            SubtitleOrigin.NATIVE_FOREIGN,
            "orig",
            {"folder": "559", "name": "MIDV-500 AZER", "lang": "orig"},
        ),
        (
            SubtitleOrigin.MACHINE,
            "zh-CN",
            {"folder": "857", "name": "MIDV-500 AZER", "lang": "zh-CN"},
        ),
    ]
    assert call_urls(web) == [MIDV_SEARCH_URL, MIDV_ITEM_URL, MIDV_ORIG_URL]

    subtitle_file = await source.download(candidates[1])
    assert subtitle_file.name == "MIDV-500 AZER-zh-CN.srt"


@pytest.mark.asyncio(loop_scope="function")
async def test_entry_links_use_own_folder_and_uppercase_region() -> None:
    """语言 srt 的 folder 取各自 href 段; zh-CN/zh-TW 大写区域码可解析并归一到 ZH_CN/ZH_TW."""
    web = FakeWeb(
        {MULTI_LANG_SEARCH_URL: MULTI_LANG_SEARCH_HTML, MULTI_LANG_ITEM_URL: MULTI_LANG_ITEM_HTML},
        {MULTI_LANG_ORIG_URL: ORIG_PAYLOAD},
    )
    source = make_source(web, config_for(allow_machine_translated=True))

    candidates = await source.search("SSIS-328-123")

    zh_cn = [c for c in candidates if c.raw_language == "zh-CN"]
    assert len(zh_cn) == 1
    assert zh_cn[0].language is SubtitleLanguage.ZH_CN
    assert zh_cn[0].origin is SubtitleOrigin.MACHINE
    assert zh_cn[0].ref == {"folder": "857", "name": "SSIS-328-123-vi", "lang": "zh-CN"}
    zh_tw = [c for c in candidates if c.raw_language == "zh-TW"]
    assert len(zh_tw) == 1
    assert zh_tw[0].language is SubtitleLanguage.ZH_TW
    assert zh_tw[0].ref == {"folder": "857", "name": "SSIS-328-123-vi", "lang": "zh-TW"}
    bn = [c for c in candidates if c.raw_language == "bn"]
    assert bn[0].ref == {"folder": "1047", "name": "SSIS-328-123-vi", "lang": "bn"}
    en = [c for c in candidates if c.raw_language == "en"]
    assert en[0].ref == {"folder": "603", "name": "SSIS-328-123-vi", "lang": "en"}

    # onclick 原轴: folder 取第三参 /subs/603/
    orig = [c for c in candidates if c.raw_language == "orig"]
    assert len(orig) == 1
    assert orig[0].ref == {"folder": "603", "name": "SSIS-328-123-vi", "lang": "orig"}

    # 下载用各自 ref 的 folder 构造 URL
    web.downloads[MULTI_LANG_ZH_CN_URL] = MACHINE_PAYLOAD
    subtitle_file = await source.download(zh_cn[0])
    assert subtitle_file.name == "SSIS-328-123-vi-zh-CN.srt"
    assert web.calls[-1][:2] == ("download_bounded", MULTI_LANG_ZH_CN_URL)


@pytest.mark.asyncio(loop_scope="function")
async def test_onclick_only_orig_with_unicode_name() -> None:
    """无 href 的原轴仅由 onclick 提供: 名称含 Unicode/空格, 下载 URL 正确编码."""
    web = FakeWeb(
        {ONCLICK_SEARCH_URL: ONCLICK_SEARCH_HTML, ONCLICK_ITEM_URL: ONCLICK_ONLY_ITEM_HTML},
        {ONCLICK_ONLY_ORIG_URL: ORIG_PAYLOAD},
    )
    source = make_source(web, config_for())

    candidates = await source.search("JUC-336")

    assert len(candidates) == 1
    assert candidates[0].origin is SubtitleOrigin.NATIVE_FOREIGN
    assert candidates[0].raw_language == "orig"
    assert candidates[0].ref == {"folder": "1850", "name": "JUC-336_被公公", "lang": "orig"}
    assert call_urls(web) == [ONCLICK_SEARCH_URL, ONCLICK_ITEM_URL, ONCLICK_ONLY_ORIG_URL]


@pytest.mark.asyncio(loop_scope="function")
async def test_onclick_orig_merges_with_href_name_once() -> None:
    """onclick 原轴与 href 语言链接同名去重合并: 原轴候选只出现一次, 机翻候选 folder 独立."""
    web = FakeWeb(
        {ONCLICK_SEARCH_URL: ONCLICK_SEARCH_HTML, ONCLICK_ITEM_URL: ONCLICK_MERGE_ITEM_HTML},
        {ONCLICK_ONLY_ORIG_URL: ORIG_PAYLOAD},
    )
    source = make_source(web, config_for(allow_machine_translated=True))

    candidates = await source.search("JUC-336")

    assert [(c.origin, c.raw_language, c.ref) for c in candidates] == [
        (
            SubtitleOrigin.NATIVE_FOREIGN,
            "orig",
            {"folder": "1850", "name": "JUC-336_被公公", "lang": "orig"},
        ),
        (
            SubtitleOrigin.MACHINE,
            "zh-CN",
            {"folder": "857", "name": "JUC-336_被公公", "lang": "zh-CN"},
        ),
    ]


@pytest.mark.parametrize(
    "href",
    [
        "/subs/../SSIS-123.html",
        "/subs/./SSIS-123.html",
        "/subs/f1/.hidden.html",
        "/subs/../SSIS-123-x.html",
        "/subs/f1\\evil/SSIS-123.html",
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_entry_link_rejects_invalid_folder_segment(href: str) -> None:
    """folder 段仍严格: 拒绝逃逸、隐藏段与反斜杠."""
    html = f'<a href="{href}">SSIS-123</a>'
    web = FakeWeb({SEARCH_URL: html}, {})
    source = make_source(web, config_for())

    assert await source.search("SSIS-123") == []
    assert call_urls(web) == [SEARCH_URL]


@pytest.mark.parametrize(
    "ref",
    [
        {"folder": "f1", "name": "a/b", "lang": "orig"},
        {"folder": "f1", "name": "a\\b", "lang": "orig"},
        {"folder": "f1", "name": "a\x00b", "lang": "orig"},
        {"folder": "f1", "name": "a\nb", "lang": "orig"},
        {"folder": "f1", "name": "a\x7fb", "lang": "orig"},
        {"folder": "./f1", "name": "n", "lang": "orig"},
        {"folder": "f 1", "name": "n", "lang": "orig"},
        {"folder": "f1", "name": "中文", "lang": "zh_cn"},
        {"folder": "f1", "name": "n", "lang": "zh-cn-cn"},
        {"folder": "f1", "name": "n", "lang": "ZH"},
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_download_rejects_invalid_name_folder_lang(ref: dict[str, str]) -> None:
    """名称段安全校验: 拒绝路径分隔/控制字符与非法 lang; folder 仍严格 ASCII."""
    web = FakeWeb({SEARCH_URL: SEARCH_HTML, ITEM_URL: ITEM_HTML}, {ORIG_URL: ORIG_PAYLOAD})
    source = make_source(web, config_for())

    with pytest.raises(SubtitleSourceError):
        await source.download(candidate_for(**ref))
    assert web.calls == []


@pytest.mark.parametrize(
    ("folder", "lang", "url", "payload", "expected_name"),
    [
        ("559", "orig", MIDV_ORIG_URL, ORIG_PAYLOAD, "MIDV-500 AZER-orig.srt"),
        ("857", "zh-CN", MIDV_ZH_CN_URL, MACHINE_PAYLOAD, "MIDV-500 AZER-zh-CN.srt"),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_download_quotes_space_name_and_preserves_lang_case(
    folder: str,
    lang: str,
    url: str,
    payload: bytes,
    expected_name: str,
) -> None:
    """download 用 quote(name, safe="") 编码空格, 语言码保留大小写."""
    web = FakeWeb({}, {url: payload})
    source = make_source(web, config_for())

    subtitle_file = await source.download(candidate_for(folder=folder, name="MIDV-500 AZER", lang=lang))

    assert subtitle_file.name == expected_name
    assert web.calls[0][:2] == ("download_bounded", url)
