"""HttpClient: HTML 拦截启发式, 浏览器渲染契约与按来源策略 (auto 直连遇挑战后切换)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from amane.config import SiteConfig
from amane.crawlers.http import HttpClient
from amane.enums import BrowserBackendName, BrowserMode
from amane.net.connectivity import ConnectivityStatus
from amane.net.errors import FailureKind, FailureReason, RequestError, RequestFailure, SourceError

_URL = "https://example.com/spa"


class _FakeResponse:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code


@pytest.fixture
def mock_web():
    return AsyncMock()


@pytest.fixture
def mock_browser():
    browser = AsyncMock()
    browser.resolve = MagicMock(return_value=BrowserBackendName.CAMOUFOX)
    return browser


@pytest.fixture
def client(mock_web, mock_browser):
    """拦截启发式与显式渲染用例: 关掉 auto, 避免直连命中挑战时切换."""
    return HttpClient(web=mock_web, browser=mock_browser, browser_mode=BrowserMode.OFF)


@pytest.mark.asyncio
async def test_get_html_passes_through_normal_page(client, mock_web):
    mock_web.get_text.return_value = "<html><body>Normal Page</body></html>"
    assert await client.get_html("https://example.com/") == "<html><body>Normal Page</body></html>"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("html", "reason"),
    [
        ("", FailureReason.EMPTY_RESPONSE),
        ("just a moment... cloudflare challenge", FailureReason.CLOUDFLARE_CHALLENGE),
        ("This content is not available in your region", FailureReason.GEO_RESTRICTED),
    ],
)
async def test_get_html_raises_source_error_on_block(client, mock_web, html: str, reason: FailureReason):
    mock_web.get_text.return_value = html
    with pytest.raises(SourceError) as exc:
        await client.get_html("https://example.com/")
    assert exc.value.reason == reason


@pytest.mark.asyncio
async def test_post_html_forwards_form(client, mock_web):
    mock_web.post_text.return_value = "<html><body>Normal Page</body></html>"

    assert await client.post_html("https://example.com/search", data={"sn": "SERO-025"}) == (
        "<html><body>Normal Page</body></html>"
    )
    mock_web.post_text.assert_awaited_once_with(
        "https://example.com/search", data={"sn": "SERO-025"}, headers=None, cookies=None, encoding="utf-8"
    )


@pytest.mark.asyncio
async def test_post_html_raises_source_error_on_block(client, mock_web):
    mock_web.post_text.return_value = "just a moment... cloudflare challenge"

    with pytest.raises(SourceError) as exc:
        await client.post_html("https://example.com/search", data={"sn": "SERO-025"})

    assert exc.value.reason == FailureReason.CLOUDFLARE_CHALLENGE


@pytest.mark.asyncio
async def test_render_returns_page_with_host_scope(client, mock_browser):
    mock_browser.get_page.return_value = ("<html><body>Rendered</body></html>", None)

    assert await client._render(_URL) == "<html><body>Rendered</body></html>"

    call = mock_browser.get_page.await_args
    assert call.args == (_URL,)
    assert call.kwargs["scope"] == "example.com"
    assert call.kwargs["backend"] is None
    assert call.kwargs["timeout"] == 30000.0


# 后端失败已带结构化语义: 超时与未解决的挑战不能退化成通用错误.
_FAILURE_CASES: list[tuple[RequestFailure, FailureReason]] = [
    (RequestFailure(kind=FailureKind.TIMEOUT, message="timeout"), FailureReason.TIMEOUT),
    (
        RequestFailure(kind=FailureKind.UNEXPECTED, message="challenge", reason=FailureReason.CLOUDFLARE_CHALLENGE),
        FailureReason.CLOUDFLARE_CHALLENGE,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "reason"), _FAILURE_CASES)
async def test_render_maps_backend_failure(client, mock_browser, failure: RequestFailure, reason: FailureReason):
    mock_browser.get_page.return_value = (None, failure)

    with pytest.raises(RequestError) as exc:
        await client._render(_URL)

    assert (exc.value.reason, exc.value.message) == (reason, failure.message)


@pytest.mark.asyncio
async def test_render_rejects_block_page(client, mock_browser):
    mock_browser.get_page.return_value = ("<html>just a moment... cloudflare</html>", None)

    with pytest.raises(SourceError) as exc:
        await client._render(_URL)

    assert exc.value.reason == FailureReason.CLOUDFLARE_CHALLENGE


@pytest.mark.asyncio
async def test_render_no_browser_raises(mock_web):
    client = HttpClient(web=mock_web, browser=None)

    with pytest.raises(RequestError, match="browser backend disabled") as exc:
        await client._render(_URL)

    assert exc.value.reason == FailureReason.UNEXPECTED


def test_for_source_without_config_returns_same_client(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)

    assert client.for_source("javdb", None) is client
    assert client.for_source("javdb", SiteConfig()) is not client


@pytest.mark.asyncio
async def test_always_source_routes_get_html_through_browser(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser, browser_timeout=12345)
    view = client.for_source(
        "minnano",
        SiteConfig(use_browser=BrowserMode.ALWAYS, browser_backend=BrowserBackendName.CAMOUFOX),
    )
    mock_browser.get_page.return_value = ("<html><body>ok</body></html>", None)

    text = await view.get_html("https://www.minnano-av.com/search_result.php", cookies={"a": "b"})

    assert text == "<html><body>ok</body></html>"
    mock_web.get_text.assert_not_awaited()
    call = mock_browser.get_page.await_args
    assert call.args[0] == "https://www.minnano-av.com/search_result.php"
    assert call.kwargs["scope"] == "minnano"
    assert call.kwargs["backend"] is BrowserBackendName.CAMOUFOX
    assert call.kwargs["cookies"] == {"a": "b"}
    assert call.kwargs["timeout"] == 12345
    assert call.kwargs["network_idle_timeout"] == 3000.0


@pytest.mark.asyncio
async def test_get_html_passes_selector_and_skips_network_idle(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig(use_browser=BrowserMode.ALWAYS))
    mock_browser.get_page.return_value = ("<html><body>ok</body></html>", None)

    await view.get_html("https://www.minnano-av.com/search_result.php", wait_for="#tbllist")

    call = mock_browser.get_page.await_args
    assert call.kwargs["wait_for"] == "#tbllist"
    assert call.kwargs["network_idle_timeout"] is None


@pytest.mark.asyncio
async def test_auto_challenge_switch_keeps_selector(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig())
    mock_web.get_text.return_value = "just a moment... cloudflare"
    mock_browser.get_page.return_value = ("<html><body>ok</body></html>", None)

    await view.get_html("https://www.minnano-av.com/search_result.php", wait_for="#tbllist")

    call = mock_browser.get_page.await_args
    assert call.kwargs["wait_for"] == "#tbllist"
    assert call.kwargs["network_idle_timeout"] is None


@pytest.mark.asyncio
async def test_get_html_ignores_selector_on_direct_response(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig())
    mock_web.get_text.return_value = "<html>ok</html>"

    assert await view.get_html("https://javdb.com/", wait_for="#x") == "<html>ok</html>"
    mock_browser.get_page.assert_not_awaited()


# auto: 默认直连; 首次命中 Cloudflare 挑战后该来源改用浏览器并保持.


@pytest.mark.asyncio
async def test_auto_source_uses_direct_first(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig())
    mock_web.get_text.return_value = "<html>ok</html>"

    assert await view.get_html("https://www.minnano-av.com/search_result.php") == "<html>ok</html>"
    mock_browser.get_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_source_switches_to_browser_after_challenge(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig())
    mock_web.get_text.return_value = "just a moment... cloudflare"
    mock_browser.get_page.return_value = ("<html>rendered</html>", None)

    first = await view.get_html("https://www.minnano-av.com/search_result.php")
    second = await view.get_html("https://www.minnano-av.com/actress_list.php")

    assert (first, second) == ("<html>rendered</html>", "<html>rendered</html>")
    mock_web.get_text.assert_awaited_once()
    assert [call.kwargs["scope"] for call in mock_browser.get_page.await_args_list] == ["minnano", "minnano"]


@pytest.mark.asyncio
async def test_auto_switch_is_shared_across_views_of_same_source(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    first = client.for_source("minnano", SiteConfig())
    other = client.for_source("minnano", SiteConfig())
    mock_web.get_text.return_value = "just a moment... cloudflare"
    mock_browser.get_page.return_value = ("<html>rendered</html>", None)

    await first.get_html("https://a.example/")
    mock_web.get_text.reset_mock()

    assert await other.get_html("https://a.example/") == "<html>rendered</html>"
    mock_web.get_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_source_without_browser_reports_challenge(mock_web):
    client = HttpClient(web=mock_web, browser=None)
    view = client.for_source("minnano", SiteConfig())
    mock_web.get_text.return_value = "just a moment... cloudflare"

    with pytest.raises(SourceError) as exc:
        await view.get_html("https://a.example/")

    assert exc.value.reason is FailureReason.CLOUDFLARE_CHALLENGE


@pytest.mark.asyncio
async def test_auto_source_with_disabled_backend_reports_challenge(mock_web):
    browser = MagicMock()
    browser.resolve.return_value = None
    browser.get_page = AsyncMock()
    client = HttpClient(web=mock_web, browser=browser)
    view = client.for_source("minnano", SiteConfig())
    mock_web.get_text.return_value = "just a moment... cloudflare"

    with pytest.raises(SourceError):
        await view.get_html("https://a.example/")

    browser.get_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_off_source_never_switches(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig(use_browser=BrowserMode.OFF))
    mock_web.get_text.return_value = "just a moment... cloudflare"

    with pytest.raises(SourceError):
        await view.get_html("https://a.example/")

    mock_browser.get_page.assert_not_awaited()


# 连通性探测与刮削同形态: 渲染视图落浏览器, 结论复用同一套失败语义.

_RENDER_CHECK_CASES: list[tuple[str | None, RequestFailure | None, ConnectivityStatus, FailureReason | None]] = [
    ("<html>ok</html>", None, ConnectivityStatus.OK, None),
    (
        None,
        RequestFailure(kind=FailureKind.UNEXPECTED, message="challenge", reason=FailureReason.CLOUDFLARE_CHALLENGE),
        ConnectivityStatus.FAILED,
        FailureReason.CLOUDFLARE_CHALLENGE,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("html", "failure", "status", "reason"), _RENDER_CHECK_CASES)
async def test_check_uses_browser_for_render_view(
    mock_web,
    mock_browser,
    html: str | None,
    failure: RequestFailure | None,
    status: ConnectivityStatus,
    reason: FailureReason | None,
):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig(use_browser=BrowserMode.ALWAYS))
    mock_browser.get_page.return_value = (html, failure)

    outcome = await view.check(_URL)

    assert (outcome.status, outcome.reason) == (status, reason)
    mock_web.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_auto_keeps_direct_when_reachable(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig())
    mock_web.request.return_value = _FakeResponse("<html>ok</html>")

    outcome = await view.check(_URL)

    assert outcome.status is ConnectivityStatus.OK
    mock_browser.get_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_auto_switches_on_challenge_and_stays(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("minnano", SiteConfig())
    mock_web.request.return_value = _FakeResponse("just a moment... cloudflare")
    mock_browser.get_page.return_value = ("<html>ok</html>", None)

    first = await view.check(_URL)

    assert first.status is ConnectivityStatus.OK
    assert mock_browser.get_page.await_count == 1

    mock_web.request.reset_mock()
    second = await view.check(_URL)

    assert second.status is ConnectivityStatus.OK
    mock_web.request.assert_not_awaited()


# auto: 直连在**传输层**失败 (超时 / SSL 断连) 时也升级到浏览器.
#
# 浏览器走的是另一条传输路径 (真实浏览器进程, 自己的 TLS 栈与连接池), 直连的 curl 超时或
# SSL 握手中断不必然在渲染路径复现 —— 例如 curl 与目标站 TLS 指纹不兼容时直连必失败而
# 渲染可能成功. 实测这类失败占绝大多数 (curl 28 超时、curl 35 SSL 断连), 不升级等于放弃
# 唯一可能成功的路径.


def _transport_error(kind: FailureKind, message: str) -> RequestError:
    return RequestError(_URL, RequestFailure(kind=kind, message=message))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "message"),
    [
        (FailureKind.TIMEOUT, "timeout"),
        (FailureKind.CURL, "curl error: curl: (28) Connection timed out"),
        (FailureKind.CURL, "curl error: curl: (35) BoringSSL SSL_connect error"),
    ],
)
async def test_auto_escalates_to_browser_on_transport_failure(mock_web, mock_browser, kind, message):
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig())
    mock_web.get_text.side_effect = _transport_error(kind, message)
    mock_browser.get_page.return_value = ("<html>rendered</html>", None)

    assert await view.get_html(_URL) == "<html>rendered</html>"

    mock_browser.get_page.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_escalation_sticks_for_later_requests(mock_web, mock_browser):
    """升级后该来源改用浏览器并保持 —— 与挑战页升级同一条语义."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig())
    mock_web.get_text.side_effect = _transport_error(FailureKind.TIMEOUT, "timeout")
    mock_browser.get_page.return_value = ("<html>rendered</html>", None)

    first = await view.get_html(_URL)
    second = await view.get_html("https://javdb.com/other")

    assert (first, second) == ("<html>rendered</html>", "<html>rendered</html>")
    mock_web.get_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_transport_escalation_shared_across_views_of_same_source(mock_web, mock_browser):
    client = HttpClient(web=mock_web, browser=mock_browser)
    first = client.for_source("javdb", SiteConfig())
    other = client.for_source("javdb", SiteConfig())
    mock_web.get_text.side_effect = _transport_error(FailureKind.CURL, "curl error: curl: (35) SSL")
    mock_browser.get_page.return_value = ("<html>rendered</html>", None)

    await first.get_html(_URL)
    mock_web.get_text.reset_mock()

    assert await other.get_html(_URL) == "<html>rendered</html>"
    mock_web.get_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_transport_failure_does_not_escalate(mock_web, mock_browser):
    """非传输层的失败 (HTTP 5xx / 地域限制) 不升级: 换条路径也是同样的结果."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig())
    mock_web.get_text.side_effect = RequestError(
        _URL, RequestFailure(kind=FailureKind.HTTP_STATUS, status=500, message="HTTP 500")
    )

    with pytest.raises(RequestError) as exc:
        await view.get_html(_URL)

    assert exc.value.reason is FailureReason.SERVER_ERROR
    mock_browser.get_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_transport_failure_without_browser_reports_original_error(mock_web):
    """没有浏览器可用时, 保留原始的传输层错误 (不吞掉也不改判)."""
    client = HttpClient(web=mock_web, browser=None)
    view = client.for_source("javdb", SiteConfig())
    mock_web.get_text.side_effect = _transport_error(FailureKind.TIMEOUT, "timeout")

    with pytest.raises(RequestError) as exc:
        await view.get_html(_URL)

    assert exc.value.reason is FailureReason.TIMEOUT


@pytest.mark.asyncio
async def test_transport_failure_with_off_mode_does_not_escalate(mock_web, mock_browser):
    """``use_browser=off`` 的来源不升级 —— 策略显式关闭了浏览器."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig(use_browser=BrowserMode.OFF))
    mock_web.get_text.side_effect = _transport_error(FailureKind.TIMEOUT, "timeout")

    with pytest.raises(RequestError) as exc:
        await view.get_html(_URL)

    assert exc.value.reason is FailureReason.TIMEOUT
    mock_browser.get_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_escalates_to_browser_on_transport_failure(mock_web, mock_browser):
    """网络检测同样升级 —— 否则检测页与实际刮削给出相反的结论."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig())
    mock_web.request.side_effect = _transport_error(FailureKind.TIMEOUT, "timeout")
    mock_browser.get_page.return_value = ("<html>ok</html>", None)

    outcome = await view.check(_URL)

    assert outcome.status is ConnectivityStatus.OK
    mock_browser.get_page.assert_awaited_once()


@pytest.mark.asyncio
async def test_prefer_renders_first_without_touching_direct_path(mock_web, mock_browser):
    """prefer 直接走浏览器: 不先试直连, 因此没有任何 60s 等待."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig(use_browser=BrowserMode.PREFER))
    mock_browser.get_page.return_value = ("<html>rendered</html>", None)

    assert await view.get_html(_URL) == "<html>rendered</html>"

    mock_web.get_text.assert_not_awaited()
    mock_browser.get_page.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            RequestError(_URL, RequestFailure(kind=FailureKind.TIMEOUT, message="browser timeout")), id="request-error"
        ),
        pytest.param(SourceError(FailureReason.CLOUDFLARE_CHALLENGE, detail=_URL), id="challenge-page"),
    ],
)
async def test_prefer_falls_back_to_direct(mock_web, mock_browser, failure):
    """prefer 的浏览器失败后回退直连 —— 两条传输路径互为备份."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig(use_browser=BrowserMode.PREFER))
    mock_browser.get_page.side_effect = failure
    mock_web.get_text.return_value = "<html>direct</html>"

    assert await view.get_html(_URL) == "<html>direct</html>"

    mock_browser.get_page.assert_awaited_once()
    mock_web.get_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_prefer_propagates_when_both_paths_fail(mock_web, mock_browser):
    """浏览器与直连都失败时上报直连的失败 —— 它与用户配置的"优先"方向相反, 信息量更大."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig(use_browser=BrowserMode.PREFER))
    mock_browser.get_page.side_effect = SourceError(FailureReason.CLOUDFLARE_CHALLENGE, detail=_URL)
    mock_web.get_text.side_effect = _transport_error(FailureKind.TIMEOUT, "direct timeout")

    with pytest.raises(RequestError):
        await view.get_html(_URL)


@pytest.mark.asyncio
async def test_always_propagates_browser_failure_without_fallback(mock_web, mock_browser):
    """always 不回退: 它明确要求渲染结果, 静默换路径会掩盖渲染后端的故障."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig(use_browser=BrowserMode.ALWAYS))
    mock_browser.get_page.side_effect = SourceError(FailureReason.CLOUDFLARE_CHALLENGE, detail=_URL)
    mock_web.get_text.return_value = "<html>direct</html>"

    with pytest.raises(SourceError):
        await view.get_html(_URL)

    mock_web.get_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_prefer_does_not_escalate_or_switch_scope(mock_web, mock_browser):
    """prefer 不参与 auto 的升级集合: 它的浏览器路径失败是回退直连, 不是"记住该站需要浏览器"."""
    client = HttpClient(web=mock_web, browser=mock_browser)
    view = client.for_source("javdb", SiteConfig(use_browser=BrowserMode.PREFER))
    mock_browser.get_page.side_effect = SourceError(FailureReason.CLOUDFLARE_CHALLENGE, detail=_URL)
    mock_web.get_text.side_effect = _transport_error(FailureKind.TIMEOUT, "direct timeout")

    with pytest.raises(RequestError):
        await view.get_html(_URL)

    assert "javdb" not in client._policy.switched
