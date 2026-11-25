"""爬虫 HTTP 封装: HTML 按来源策略在直连与浏览器之间路由.

``get_html`` 是浏览器渲染的唯一入口. 四档策略: ``prefer`` 先用浏览器, 失败回退直连;
``always`` 一律渲染; ``off`` 一律直连; ``auto`` 先直连, 首次命中 Cloudflare 挑战或传输层
失败后该来源改用浏览器并保持 (进程内记忆, 重启归零). 判定集中在 ``RenderPolicy``, 派生视图
共享已切换的 scope. 表单 POST 用 ``post_html``, 浏览器渲染只提供 GET, 因此该路径一律直连.
``get_json`` / ``get_bytes`` / ``download`` 永远直连, 不走 HTML 拦截启发式.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import structlog

from ..enums import BrowserMode
from ..net.connectivity import ConnectivityOutcome, probe_get
from ..net.errors import FailureKind, FailureReason, RequestError, RequestFailure, SourceError, classify_block

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from ..config import SiteConfig
    from ..enums import BrowserBackendName
    from ..net.browser import BrowserClient
    from ..net.http import WebClient

logger = structlog.get_logger()

# 渲染路径收尾前的网络静默上限: 挑战页与长轮询页面永远不会 idle, 到点就按当前正文继续.
_NETWORK_IDLE_TIMEOUT_MS = 3000.0

#: 可升级到浏览器的**传输层**失败.
#:
#: 浏览器走的是**另一条传输路径** (真实浏览器进程, 自己的 TLS 栈与连接池), 直连的 curl
#: 超时或 SSL 握手中断**不必然**在渲染路径复现 —— 例如 curl 与目标站的 TLS 指纹不兼容时,
#: 直连必失败而渲染可能成功. 实测这类失败占绝大多数 (curl 28 超时、curl 35 SSL 断连),
#: 不升级就等于放弃了唯一可能成功的路径.
#:
#: HTTP 4xx/5xx、地域限制、未找到等**非传输层**失败不升级: 换条路径也是同样的结果.
_ESCALATABLE_TRANSPORT_FAILURES = frozenset(
    {
        FailureReason.TIMEOUT,
        FailureReason.NETWORK,
    }
)


@dataclass
class RenderPolicy:
    """按来源的浏览器策略; 派生视图共享同一个 ``switched`` 集合."""

    mode: BrowserMode
    switched: set[str]
    available: Callable[[], bool]

    def should_render(self, scope: str) -> bool:
        """本次请求是否直接走浏览器 (不先试直连).

        ``always`` / ``prefer`` 一律走浏览器 —— 两者差别只在浏览器失败之后: ``always``
        直接上报失败, ``prefer`` 回退直连 (见 ``get_html``).
        """
        if self.mode in (BrowserMode.ALWAYS, BrowserMode.PREFER):
            return True
        return self.mode is BrowserMode.AUTO and scope in self.switched

    def escalate(self, scope: str, reason: FailureReason | None) -> bool:
        """直连结果命中可升级的失败且策略允许时, 记下该 scope 并返回 True.

        两类可升级的失败: Cloudflare 挑战页 (正文可判) 与传输层失败 (超时 / SSL 断连 /
        连接错误, 见 ``_ESCALATABLE_TRANSPORT_FAILURES``).

        只有 ``auto`` 会升级: ``off`` 明确要求直连, ``prefer`` / ``always`` 本就走浏览器,
        回退方向反过来 (``prefer`` 的浏览器失败回退直连, 见 ``get_html``).
        """
        if reason is None:
            return False
        if reason is not FailureReason.CLOUDFLARE_CHALLENGE and reason not in _ESCALATABLE_TRANSPORT_FAILURES:
            return False
        if self.mode is not BrowserMode.AUTO or not self.available():
            return False
        self.switched.add(scope)
        return True


class HttpClient:
    """构造函数注入 WebClient / BrowserClient. 按来源策略由 ``for_source`` 派生."""

    def __init__(
        self,
        web: WebClient,
        browser: BrowserClient | None = None,
        *,
        source: str | None = None,
        browser_mode: BrowserMode = BrowserMode.AUTO,
        browser_backend: BrowserBackendName | None = None,
        browser_timeout: float = 30000.0,
        browser_required: set[str] | None = None,
    ):
        self._web = web
        self._browser = browser
        self._source = source
        self._browser_backend = browser_backend
        self._browser_timeout = browser_timeout
        self._policy = RenderPolicy(
            mode=browser_mode,
            switched=browser_required if browser_required is not None else set(),
            available=lambda: browser is not None and browser.resolve(browser_backend) is not None,
        )

    @property
    def web_client(self) -> WebClient:
        """Shared low-level client exposed to trusted source plugins."""
        return self._web

    def for_source(self, source: str, config: SiteConfig | None) -> HttpClient:
        """派生绑定来源的视图; 无来源配置时返回原对象."""
        if config is None:
            return self
        return HttpClient(
            self._web,
            self._browser,
            source=source,
            browser_mode=config.use_browser,
            browser_backend=config.browser_backend,
            browser_timeout=self._browser_timeout,
            browser_required=self._policy.switched,
        )

    async def get_text(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        encoding: str = "utf-8",
    ) -> str:
        return await self._web.get_text(url, headers=headers, cookies=cookies, encoding=encoding)

    async def get_html(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        encoding: str = "utf-8",
        wait_for: str | None = None,
    ) -> str:
        """取 HTML; ``wait_for`` 只在渲染路径生效 (等元素可见), 直连时忽略."""
        scope = self._scope(url)
        if self._policy.should_render(scope):
            try:
                return await self._render(url, headers=headers, cookies=cookies, wait_for=wait_for)
            except (RequestError, SourceError) as exc:
                # prefer: 浏览器优先, 失败回退直连 —— 两条传输路径互为备份. 其它模式的渲染失败
                # 直接上报 (always 明确要求渲染, auto 的升级已经用过直连).
                if self._policy.mode is not BrowserMode.PREFER:
                    raise
                logger.info(
                    "prefer: browser failed, falling back to direct",
                    url=url,
                    scope=scope,
                    error=str(exc),
                )
        try:
            text = await self.get_text(url, headers=headers, cookies=cookies, encoding=encoding)
        except RequestError as exc:
            # 直连在**传输层**就失败了 (超时 / SSL 断连): 浏览器走另一条传输路径, 可能成功.
            if not self._policy.escalate(scope, exc.reason):
                raise
            logger.info(
                "escalate to browser after transport failure",
                url=url,
                scope=scope,
                reason=exc.reason,
                detail=exc.message,
            )
            return await self._render(url, headers=headers, cookies=cookies, wait_for=wait_for)
        reason = classify_block(text)
        if reason is None:
            if wait_for is not None:
                logger.debug("wait_for ignored on direct response", url=url, selector=wait_for)
            return text
        if self._policy.escalate(scope, reason):
            return await self._render(url, headers=headers, cookies=cookies, wait_for=wait_for)
        raise SourceError(reason, detail=url)

    async def post_html(
        self,
        url: str,
        *,
        data: Any,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        encoding: str = "utf-8",
    ) -> str:
        """表单 POST 取 HTML. 浏览器渲染只提供 GET, 该路径一律直连, 拦截判定与 ``get_html`` 相同."""
        text = await self._web.post_text(url, data=data, headers=headers, cookies=cookies, encoding=encoding)
        reason = classify_block(text)
        if reason is not None:
            raise SourceError(reason, detail=url)
        return text

    async def get_json(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> Any:
        return await self._web.get_json(url, headers=headers, cookies=cookies)

    async def get_bytes(self, url: str, *, headers: dict[str, str] | None = None) -> bytes:
        return await self._web.get_bytes(url, headers=headers)

    async def post_json(
        self,
        url: str,
        *,
        json: Any,
        headers: dict[str, str] | None = None,
    ) -> Any:
        return await self._web.post_json(url, json=json, headers=headers)

    async def _render(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        wait_for: str | None = None,
        timeout: float | None = None,
        network_idle: bool = True,
    ) -> str:
        # 未配置后端或获取失败抛 RequestError; 拦截页抛 SourceError.
        if self._browser is None:
            raise RequestError(url, RequestFailure(kind=FailureKind.UNEXPECTED, message="browser backend disabled"))
        await self._web.acquire(url)
        html, failure = await self._browser.get_page(
            url,
            scope=self._scope(url),
            backend=self._browser_backend,
            cookies=cookies,
            headers=headers,
            wait_for=wait_for,
            timeout=timeout if timeout is not None else self._browser_timeout,
            # 有选择器时它就是就绪信号; 没有才退回到有上限的网络静默. 探测不必等静默.
            network_idle_timeout=None if wait_for is not None or not network_idle else _NETWORK_IDLE_TIMEOUT_MS,
        )
        if html is None:
            raise RequestError(
                url, failure or RequestFailure(kind=FailureKind.UNEXPECTED, message="browser fetch failed")
            )
        reason = classify_block(html)
        if reason is not None:
            raise SourceError(reason, detail=url)
        return html

    async def check(
        self, url: str, *, headers: dict[str, str] | None = None, cookies: dict[str, str] | None = None
    ) -> ConnectivityOutcome:
        """按本视图的请求形态探测: 渲染视图经浏览器, 否则单次 HTTP GET; auto 命中挑战后切换."""
        scope = self._scope(url)
        if self._policy.should_render(scope):
            return await self._check_rendered(url, headers=headers, cookies=cookies)
        outcome = await probe_get(self._web, url, cookies=cookies, headers=headers)
        if self._policy.escalate(scope, outcome.reason):
            return await self._check_rendered(url, headers=headers, cookies=cookies)
        return outcome

    async def _check_rendered(
        self, url: str, *, headers: dict[str, str] | None, cookies: dict[str, str] | None
    ) -> ConnectivityOutcome:
        try:
            await self._render(url, headers=headers, cookies=cookies, network_idle=False)
        except SourceError as exc:
            return ConnectivityOutcome.failed(exc.reason, url=exc.url or url, http_status=exc.http_status)
        return ConnectivityOutcome.ok(url, None)

    def _scope(self, url: str) -> str:
        return self._source or urlparse(url).hostname or url

    async def download(self, url: str, dest: Path) -> bool:
        # 失败返回 False, 不抛异常.
        # 不传 egress: 刮削要下载内网 LAN 镜像, 地址判定会让这些来源全部失败; 协议白名单仍是全局底线.
        return await self._web.download(url, dest)
