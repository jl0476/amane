"""出站策略: 协议白名单与内网地址判定. 用例不发起 HTTP 请求: 地址取自字面量或本机 hosts, 解析可替换."""

import pytest

from amane.net.egress import (
    EgressPolicy,
    is_internal_address,
    proxy_accepted_by_curl,
    proxy_accepted_by_httpx,
    proxy_host_accepted,
)
from amane.net.errors import EgressRejected, RequestError


class TestScheme:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "gopher://127.0.0.1:6379/_INFO",
            "ftp://example.com/a.jpg",
            "data:text/html,<script>alert(1)</script>",
            "/api/resources/abcdef",
            "example.com/a.jpg",
            "http://[::1/a.jpg",
            "",
        ],
    )
    async def test_rejects_non_http(self, url: str):
        with pytest.raises(RequestError):
            await EgressPolicy(allow_private=True).ensure_allowed(url)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", ["http://example.com/a.jpg", "https://example.com/a.jpg"])
    async def test_accepts_http(self, url: str):
        await EgressPolicy(allow_private=True).ensure_allowed(url)


class TestAddress:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8000/a.jpg",
            "http://localhost/a.jpg",
            "http://10.1.2.3/a.jpg",
            "http://172.16.0.1/a.jpg",
            "http://192.168.1.1/a.jpg",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/a.jpg",
            "http://0.0.0.0/a.jpg",
            "http://[::1]/a.jpg",
            "http://[::ffff:127.0.0.1]/a.jpg",
            "http://[64:ff9b::7f00:1]/a.jpg",
            # 数值写法: curl 把前两种分别按十进制 / 八进制解析, 与 getaddrinfo 的结论不同.
            "http://2130706433/a.jpg",
            "http://0177.0.0.1/a.jpg",
            "http://127.1/a.jpg",
            "http://0x7f.1/a.jpg",
        ],
    )
    async def test_rejects_internal(self, url: str):
        with pytest.raises(EgressRejected):
            await EgressPolicy().ensure_allowed(url)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", ["http://8.8.8.8/a.jpg", "https://93.184.216.34:8443/a.jpg"])
    async def test_allows_public_literal(self, url: str):
        await EgressPolicy().ensure_allowed(url)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", ["http://example.com:99999/a.jpg", "https://example.com:-1/a.jpg"])
    async def test_rejects_invalid_port(self, url: str):
        with pytest.raises(RequestError):
            await EgressPolicy().ensure_allowed(url)

    @pytest.mark.asyncio
    async def test_rejects_host_with_any_private_record(self, monkeypatch: pytest.MonkeyPatch):
        """双栈主机同时给出公网与内网地址时整体拒绝: 放行等于让 curl 自己选连接目标."""

        async def _resolve(host: str, port: int) -> set[str]:
            return {"93.184.216.34", "10.0.0.9"}

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        with pytest.raises(RequestError):
            await EgressPolicy().ensure_allowed("https://dual.example/a.jpg")

    @pytest.mark.asyncio
    async def test_resolution_error_blocks(self, monkeypatch: pytest.MonkeyPatch):
        async def _resolve(host: str, port: int) -> set[str]:
            raise OSError("resolver down")

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        with pytest.raises(RequestError):
            await EgressPolicy().ensure_allowed("https://nx.example/a.jpg")

    @pytest.mark.asyncio
    async def test_empty_resolution_blocks(self, monkeypatch: pytest.MonkeyPatch):
        async def _resolve(host: str, port: int) -> set[str]:
            return set()

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        with pytest.raises(RequestError):
            await EgressPolicy().ensure_allowed("https://empty.example/a.jpg")

    @pytest.mark.asyncio
    async def test_resolution_failure_is_not_a_rejection(self, monkeypatch: pytest.MonkeyPatch):
        """解析失败属于网络故障: 调用方不能据此告诉用户地址不合规."""

        async def _resolve(host: str, port: int) -> set[str]:
            raise OSError("resolver down")

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        with pytest.raises(RequestError) as excinfo:
            await EgressPolicy().ensure_allowed("https://nx.example/a.jpg")

        assert not isinstance(excinfo.value, EgressRejected)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("address", ["198.18.18.132", "2001:2::8", "2001::80f2:f51d"])
    async def test_unroutable_resolution_allowed(self, monkeypatch: pytest.MonkeyPatch, address: str):
        """fake-IP DNS 与 DNS 封堵应答给出的地址不指向内网: 放行, 连不通由真实连接报错."""

        async def _resolve(host: str, port: int) -> set[str]:
            return {address}

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        await EgressPolicy().ensure_allowed("https://pics.example/a.jpg")

    @pytest.mark.asyncio
    async def test_allow_private_skips_resolution(self, monkeypatch: pytest.MonkeyPatch):
        calls: list[str] = []

        async def _resolve(host: str, port: int) -> set[str]:
            calls.append(host)
            return {"127.0.0.1"}

        monkeypatch.setattr("amane.net.egress.resolve_addresses", _resolve)

        await EgressPolicy(allow_private=True).ensure_allowed("http://127.0.0.1/a.jpg")

        assert calls == []


class TestInternalAddress:
    @pytest.mark.parametrize(
        ("address", "expected"),
        [
            ("8.8.8.8", False),
            ("2606:4700:4700::1111", False),
            ("127.0.0.1", True),
            ("10.0.0.1", True),
            ("172.16.0.1", True),
            ("192.168.0.1", True),
            ("169.254.169.254", True),
            ("100.64.0.1", True),
            ("0.0.0.0", True),
            ("::", True),
            ("::1", True),
            ("fc00::1", True),
            ("fe80::1%en0", True),
            # fake-IP DNS 与 DNS 封堵应答落在特殊用途段, 但不指向内网
            ("198.18.0.1", False),
            ("2001:2::8", False),
            ("2001::80f2:f51d", False),
            ("2001:db8::1", False),
            # IPv4 映射与 NAT64 的连接到达内嵌地址, 按内嵌地址判定
            ("::ffff:127.0.0.1", True),
            ("::ffff:8.8.8.8", False),
            ("64:ff9b::a00:1", True),
            ("64:ff9b::7f00:1", True),
            ("64:ff9b::808:808", False),
            # 本地 NAT64 前缀的内嵌位置不固定, 整段拒绝
            ("64:ff9b:1::a00:1", True),
            ("64:ff9b:1:ffff:ffff:ffff:ffff:ffff", True),
            ("64:ff9b:2::1", False),
            # 6to4 内嵌的是隧道端点, 协议 41 的包发往该地址, 但到不了其上的 TCP 服务
            ("2002:a00:1::", False),
        ],
    )
    def test_predicate(self, address: str, expected: bool):
        assert is_internal_address(address) is expected

    @pytest.mark.parametrize("address", ["", "localhost", "10.0.0.256", "2001:::1"])
    def test_rejects_non_address(self, address: str):
        with pytest.raises(ValueError, match="does not appear to be an IPv4 or IPv6 address"):
            is_internal_address(address)


class TestProxyAcceptance:
    """代理地址的接受判定以消费端 (httpx) 的规则为准.

    `urlsplit` 会剥掉 host 里的控制字符, 只看它的解析结果会漏判; httpx 拿**原串**构造,
    遇控制字符直接拒绝 —— 差异在启动期才暴露.
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://127.0.0.1:7890",
            "https://proxy.example:8443",
            "socks5://127.0.0.1:1080",
            "socks5h://user:pass@proxy.example:1080",
            "http://[::1]:1080",
            "HTTP://HOST:1080",
            "http://host:1080/path?q=1",
        ],
    )
    def test_accepts_usable_proxies(self, proxy: str):
        assert proxy_accepted_by_httpx(proxy) is True

    @pytest.mark.parametrize(
        "proxy",
        [
            "socks4://127.0.0.1:1080",
            "socks4a://127.0.0.1:1080",
            "ftp://127.0.0.1:1080",
            "ws://127.0.0.1:1080",
            "192.168.50.68:6789",
            "http://u:p@host：8080",
            "http://ho\nst:1080",
            "http://ho\tst:1080",
            "http://ho\rst:1080",
            "http://ho\x00st:1080",
            "http://ho\x0bst:1080",
            "http://ho\x1bst:1080",
            "http://ho\x7fst:1080",
        ],
    )
    def test_rejects_unusable_proxies(self, proxy: str):
        assert proxy_accepted_by_httpx(proxy) is False

    @pytest.mark.parametrize("proxy", ["http://u:p@host:99999", "http://host:0"])
    def test_port_range_is_not_this_functions_job(self, proxy: str):
        """端口越界由调用方判 (urlsplit 的 port 属性会抛错), 本函数只管 httpx 那一道.

        httpx 构造期不查端口范围, 越界端口要到真正连接时才失败 —— 因此端口越界**不**是
        httpx 拒绝的理由, 两道判定各管一段, 少了任何一道都会漏.
        """
        assert proxy_accepted_by_httpx(proxy) is True


class TestProxyAcceptanceByCurl:
    """抓取栈 (libcurl) 对代理地址的接受判定.

    libcurl 的语法要求比 httpx2 严: host 含空格或特殊字符、userinfo 含空格、password 含 ``@``
    等, httpx2 一律接受 (会百分号编码), libcurl 直接拒收 —— 只问 httpx2 会放过一批
    "保存成功但抓取必然失败"的地址.
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://user:p@ss@proxy.corp.example.com:8080",  # password 含 @
            "http://user:pa ss@1.2.3.4:8080",  # password 含空格
            "http://proxy host:3128",  # host 含空格
            "http://127.0.0.1 :1080",  # host 与端口之间有空格
            "http://ho|st:8080",  # host 含特殊字符
            "http://ho$st:8080",
            "ftp://127.0.0.1:1080",  # libcurl 不支持的代理协议
        ],
    )
    def test_rejects_syntax_errors(self, proxy: str):
        assert proxy_accepted_by_curl(proxy) is False

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://127.0.0.1:1080",
            "socks5://127.0.0.1:1080",
            "socks4://127.0.0.1:1080",
            "http://user:pass@10.0.0.1:1080",
            "http://[::1]:1080",
            "http://proxy.corp.example.com:8080",
            # 代理主机此刻不可达 —— 地址本身合法, 只是这台代理离线, 不该算配置错误
            "http://nonexistent-host-xyz.invalid:8080",
        ],
    )
    def test_accepts_valid_addresses(self, proxy: str):
        """DNS 失败与连不上**不是**语法错: 地址合法, 只是这台代理此刻不可达.

        把它算作不可用会让"代理暂时离线"的实例连配置都保存不了.
        """
        assert proxy_accepted_by_curl(proxy) is True

    def test_httpx_would_have_accepted_these(self):
        """对照: 这些地址 httpx2 全都接受 —— 只问 httpx2 会漏掉它们.

        本用例把"两个消费端的接受集不同"这件事钉住: 若哪天 libcurl 放宽了语法,
        本用例会红, 提示同步更新文档.
        """
        for proxy in (
            "http://user:p@ss@proxy.corp.example.com:8080",
            "http://proxy host:3128",
            "http://ho|st:8080",
        ):
            assert proxy_accepted_by_httpx(proxy) is True
            assert proxy_accepted_by_curl(proxy) is False


class TestProxyHostAcceptance:
    """主机名形态的判定 (不管协议).

    libcurl 对主机名里的若干字符是**静默剥离**而不是报错 (``ho\\x00st`` 实际连 ``ho``,
    ``local\\u200bhost`` 实际连 ``localhost``), 后果是流量走错出口. 判定问 httpx2 的 URL 解析.
    """

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://ho\x00st:1080",
            "http://ho\nst:1080",
            "http://ho\tst:1080",
            "http://local\u200bhost:1080",
            "http://lo\ufeffcalhost:1080",
            "http://local\u00adhost:1080",
            "http://local\u2060host:1080",
            "http://local\u034fhost:1080",
            "http://local\u00a0host:1080",
        ],
    )
    def test_rejects_malformed_host(self, proxy: str):
        assert proxy_host_accepted(proxy) is False

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://127.0.0.1:1080",
            "socks5://127.0.0.1:1080",
            # 协议不在 httpx2 的白名单里, 但**主机名**合法 —— 本站判定不管协议
            "socks4://127.0.0.1:1080",
            "socks4a://127.0.0.1:1080",
            "ftp://127.0.0.1:1080",
            "http://user:pass@proxy.corp.example.com:8080",
        ],
    )
    def test_accepts_valid_hosts(self, proxy: str):
        assert proxy_host_accepted(proxy) is True

    def test_distinguishes_from_proxy_check(self):
        """对照: httpx2 的 ``Proxy`` 带协议白名单, ``URL`` 不带.

        站点代理要判主机名却必须支持 socks4, 故只能用后者.
        """
        socks4 = "socks4://127.0.0.1:1080"
        assert proxy_accepted_by_httpx(socks4) is False
        assert proxy_host_accepted(socks4) is True
