"""出站 URL 策略: 协议白名单与内网地址判定, 以及代理地址的可用性判定.

协议是全局底线 (``WebClient`` 的每个请求都校验): curl 本身还支持 ``file`` / ``gopher`` 等协议,
而调用方的 URL 可能来自第三方数据. 地址判定按调用点开启 — 资源下载把第三方 URL 带进出站通道,
是否允许私网由调用方决定 (见 ``docs/dev/api.md``).

**代理地址**另有一组判定 (``proxy_accepted_by_httpx`` / ``proxy_accepted_by_curl``): 代理有
**两个消费端** —— 抓取的 libcurl 与播放的 httpx2, 两者接受的地址集不同且互不包含. 判定一律
**问消费端自己**, 不手写字符清单 (那种清单必然漏, 也随库版本漂移).

两个消费端对**同一个**主机名的解读也可能不同: httpx2 保留已有的 ``%xx`` 转义, libcurl 则
**先解码**再规范化 —— 于是 ``local%E2%80%8Bhost`` 在 httpx2 眼里是"含转义的主机名", 在
libcurl 眼里是"含零宽空格的主机名" (会被静默剥离). 判定因此还要问一道**解码稳定性**:
主机名解码后必须仍是它自己.
"""

from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from urllib.parse import SplitResult, unquote, urlsplit

import httpx2 as httpx
from curl_cffi import Curl, CurlError
from curl_cffi.const import CurlOpt

from .errors import EgressRejected, FailureKind, RequestError, RequestFailure

_ALLOWED_SCHEMES = frozenset({"http", "https"})

_DEFAULT_PORTS = {"http": 80, "https": 443}

_CURL_PROXY_SYNTAX_ERRORS = ("Unsupported proxy", "URL using bad/illegal format")
"""libcurl 判定代理地址**语法**非法时的错误文案片段.

两类都算语法错, 都由**地址本身的字符**引起, 与代理可达性无关:
``Unsupported proxy`` (host 含空格 / 特殊字符, 口令含 ``@`` 等) 与
``URL using bad/illegal format`` (host 含 libcurl 不接受的 Unicode 码点, 如格鲁吉亚
Asomtavruli 大写、阿拉伯 PEPET —— 实测八种运行期状态下均不出现 (3), 判定结果不随
代理可达性变化).

``Could not resolve proxy`` (DNS 失败) 与 ``Failed to connect`` (连不上) 不含这些片段 ——
它们说明地址本身合法, 只是这台代理此刻不可达.
"""

_CURL_PROXY_CHECK_TIMEOUT_MS = 5
"""代理语法判定的超时 (毫秒).

语法错误在 DNS 解析之前就被拒, 因此这个超时只在"地址合法"时才用得上 —— 用来兜住
"代理主机不可达"的连接等待, 使判定不因代理离线而变慢.
"""

_INTERNAL_NETWORKS = (
    ip_network("0.0.0.0/8"),
    ip_network("10.0.0.0/8"),
    ip_network("100.64.0.0/10"),
    ip_network("127.0.0.0/8"),
    ip_network("169.254.0.0/16"),
    ip_network("172.16.0.0/12"),
    ip_network("192.168.0.0/16"),
    ip_network("::/128"),
    ip_network("::1/128"),
    ip_network("64:ff9b:1::/48"),
    ip_network("fc00::/7"),
    ip_network("fe80::/10"),
    ip_network("fec0::/10"),
)
"""指向本机或内网的地址段. 判定只拒绝这些段, 其余地址一律放行, 不可达的地址在真实连接时失败.

不得改用 ``is_global`` / ``is_private``: 两者把 Teredo (``2001::/32``)、基准测试段 (``198.18.0.0/15``、
``2001:2::/48``) 与文档段 (``2001:db8::/32``) 等算作非公网, 而 DNS 封堵应答 (``2001::/32`` 内的随机地址)
与 fake-IP DNS (基准测试段) 恰好落在其中. 它们不指向内网, 按非公网拒绝会把网络环境问题误报为地址不合规.

``64:ff9b:1::/48`` 是本地 NAT64 前缀 (RFC 8215), 网关可将其转换为内网 IPv4; 内嵌位置随前缀长度
变化, 无法拆出判定, 因此整段拒绝."""

_NAT64_PREFIX = ip_network("64:ff9b::/96")


def _rejected(url: str, message: str, *, detail: str = "URL 不受支持") -> EgressRejected:
    return EgressRejected(url, message, detail=detail)


def _unresolved(url: str, message: str) -> RequestError:
    """解析失败按网络故障处理: 它不是策略拒绝, 调用方不应据此判断地址不合规."""
    return RequestError(url, RequestFailure(kind=FailureKind.CURL, message=message))


def _split(url: str) -> SplitResult:
    try:
        return urlsplit(url)
    except ValueError as exc:
        raise _rejected(url, f"URL 无法解析: {exc}") from exc


def ensure_http_scheme(url: str) -> None:
    """出站 URL 只接受 http(s): 其余协议不进入 curl."""
    scheme = _split(url).scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise _rejected(url, f"拒绝的协议: {scheme or '(空)'}")


def proxy_accepted_by_httpx(proxy: str) -> bool:
    """代理地址能否被 httpx2 接受.

    **以消费端的判定为准**, 不另写一套规则: httpx2 构造代理时按原串校验 URL, 对控制字符、
    非法 IDNA 主机名等一律拒绝; 而 ``urlsplit`` 会把这些字符**剥掉**, 只看它的解析结果
    就会漏判 —— 同一个地址, validator 看着正常, 而 httpx2 却拒绝, 差异发生在启动期.

    httpx2 的 ``Proxy`` 与 ``AsyncClient(proxy=...)`` 用同一套 URL 校验, 因此这里直接构造
    ``Proxy`` 即等价.

    注意它**还管协议**: httpx2 的 ``Proxy`` 只认 http/https/socks5/socks5h, 不认 socks4 /
    socks4a. 因此只用它判**全局代理** (那边两个栈都用), 站点代理要判字符时用
    ``proxy_host_accepted`` —— 后者不管协议.

    它**不**覆盖主机名的解码稳定性: ``Proxy`` 与 ``URL`` 共用同一套 ``encode_host``, 都会
    保留已有的 ``%xx`` 转义. 全局代理因此还要过 ``proxy_host_accepted`` 那一道.
    """
    try:
        httpx.Proxy(proxy)
    except httpx.InvalidURL, ValueError:
        return False
    return True


def proxy_host_accepted(proxy: str) -> bool:
    """代理地址里的**主机名**是否是消费端认可的形态 (不管协议).

    libcurl 对主机名里的若干字符是**静默剥离**而不是报错: ``ho\\x00st`` 实际连 ``ho``,
    ``local\\u200bhost`` 实际连 ``localhost`` (零宽空格 / 零宽连接符 / BOM / 软连字符这类
    格式字符都是复制粘贴时极容易带进来的). 后果不是"抓取失败", 而是**流量走错出口** ——
    比失败更坏.

    判定问 **httpx2 的 URL 解析**: 它对控制字符、非法 IDNA 主机名一律拒绝, 而这些字符
    恰恰是 libcurl 会静默改写的那一类.

    为什么不用 ``httpx2.Proxy``: 它**额外**带一个协议白名单 (不认 socks4 / socks4a), 而
    站点代理**支持** socks4 —— 整体照搬会把合法的站点代理拒掉. ``httpx2.URL`` 只校验 URL
    本身, 不管协议, 正是这里要的.

    ``urlsplit`` 不可用: 它会剥掉这些字符, 正是问题所在.

    **百分号编码形态同样要拒** (否则同一个洞换个入口又开着): httpx2 判的是**字面** ——
    它的 ``encode_host`` 保留已存在的 ``%xx`` 转义, 于是 ``local%E2%80%8Bhost`` 在它眼里
    是"一个含转义的主机名", 而 libcurl 会**先解码**再规范化, 解出零宽空格后照样静默剥离.
    因此这里额外问一道: 主机名**解码后必须仍是它自己**. 不问这一道, 原始形态与编码形态
    就会**判得不一样** —— 同一个洞换个入口又开着.

    判定只认"解码后不变": 解码会改变主机名的每一处 (``%2E`` → ``.``, ``%6C`` → ``l``,
    ``%E2%80%8B`` → 零宽空格) 都是**改写** —— 哪怕改写后的名字碰巧与某个真实主机同名, 用户
    填的也不是那个名字. 与其逐个追问"改写后指向谁", 不如要求"根本没被改写".

    **这道判定只管百分号这一条改写路径**, 不是主机身份的全部保证: IDNA 的大写折叠是另一条
    (httpx2 走 IDNA2008 并先 ``.lower()``, libcurl 走 IDNA2003). 两者对 U+1E9E (大写 ß)
    这类字符给出不同结果 —— 穷举全部非 ASCII 码点, 这种发散**只有 U+1E9E 一处**, 而触发它
    需要用户在代理地址里手工敲一个大写 ß (复制粘贴带不进), 概率极低, 故不额外判定.

    IPv6 字面量另算: 括号里的 ``%`` 是 **zone id** (链路本地的接口号), libcurl 连主机时
    把它整个丢掉 —— zone 选的是**网卡**, 不是主机, 主机身份不受影响. 故 zone 不参与"解码后
    不变"的判定, zone 本身是否合法交给 ``proxy_accepted_by_curl`` 那一道 (libcurl 对畸形
    zone 报语法错).
    """
    try:
        url = httpx.URL(proxy)
    except httpx.InvalidURL, ValueError:
        return False
    raw = url.raw_host
    host = raw.decode("ascii", "replace") if isinstance(raw, bytes) else str(raw)
    if "%" not in host:
        return True
    if _is_ipv6_literal(host):
        # IPv6 字面量: zone id 不影响主机身份.
        return True
    return unquote(host) == host


def _is_ipv6_literal(host: str) -> bool:
    """主机名是否是 IPv6 字面量 (含方括号形态).

    显式判"是不是 IPv6", 而不是"host 里有没有冒号" —— 后者的写法会在 httpx2 将来把冒号
    带进别的形态的 ``raw_host`` 时**静默放行**. httpx2 的 ``raw_host`` 只在确实是 IPv6
    字面量时才含冒号 (``http://host:1080`` 的 ``raw_host`` 是 ``host``, 端口段不在其中),
    但依赖这个巧合不是好判据.
    """
    stripped = host.strip("[]")
    return stripped.count(":") >= 2


def proxy_accepted_by_curl(proxy: str) -> bool:
    """代理地址能否被 libcurl 接受 (抓取栈).

    libcurl 对代理地址的语法要求**比 httpx2 严得多**: host 含空格或 ``| ! $ & * + , ; = " < >
    ` ^ { } ( ) \\ %20``、userinfo 含空格、password 含 ``@`` 等, httpx2 一律接受 (会百分号编码),
    libcurl 则直接拒收 (``curl: (5) Unsupported proxy syntax``). 只问 httpx2 会放过一批
    **保存成功但抓取必然失败**的地址.

    同样**不手写字符清单** —— 直接问 libcurl 自己: 设置 ``CURLOPT.PROXY`` 后触发一次
    ``perform()``, 语法错误在 DNS 解析之前就被拒, 因此**语法错**的判定不产生对外流量.

    但地址**合法**时判定会走一次代理握手 (SOCKS 握手 / HTTP CONNECT) —— 那是一次真实的对外
    连接, 故给 ``_CURL_PROXY_CHECK_TIMEOUT_MS`` 超时上限, 使代理不可达时判定不至于变慢.

    只把**语法错**算作不可用: DNS 解析失败 (``Could not resolve proxy``) 与连不上
    (``Failed to connect``) 说明地址本身合法, 只是这台代理现在不可达 —— 那是运行期状态,
    不是配置错误, 拒绝它会让"代理暂时离线"的实例无法保存配置.
    """
    curl = Curl()
    try:
        curl.setopt(CurlOpt.PROXY, proxy)
        curl.setopt(CurlOpt.URL, "http://localhost/")
        # CONNECT_ONLY: 只建连不收发, 目标固定为 localhost.
        curl.setopt(CurlOpt.CONNECT_ONLY, 1)
        curl.setopt(CurlOpt.TIMEOUT_MS, _CURL_PROXY_CHECK_TIMEOUT_MS)
        curl.setopt(CurlOpt.NOSIGNAL, 1)
        curl.perform()
        return True
    except CurlError as exc:
        text = str(exc)
        return not any(marker in text for marker in _CURL_PROXY_SYNTAX_ERRORS)
    finally:
        curl.close()


def is_internal_address(address: str) -> bool:
    """地址是否指向本机或内网. 按内嵌地址判定的 IPv6 形态有两种: IPv4 映射由内核直接连接内嵌地址,
    well-known NAT64 前缀 (``64:ff9b::/96``) 由网关转换后连接内嵌地址.

    已知边界: RFC 6052 允许网络自选 /32–/96 的 NAT64 前缀, 这类前缀不拆出判定, 其中内嵌的内网地址
    会被放行. 本地 NAT64 前缀 ``64:ff9b:1::/48`` 整段列入 ``_INTERNAL_NETWORKS``. 6to4 / Teredo 内嵌的
    是隧道端点: 封装后的包发往内嵌地址, 但到不了其上的 TCP 服务, 不拆出判定."""
    ip = ip_address(address)
    if isinstance(ip, IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64_PREFIX:
            ip = IPv4Address(int(ip) & 0xFFFFFFFF)
    return any(ip in network for network in _INTERNAL_NETWORKS)


async def resolve_addresses(host: str, port: int) -> set[str]:
    """解析 host 的全部地址. 模块级函数便于测试替换, 策略对象自身不发起 I/O."""
    infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    return {str(info[4][0]) for info in infos}


def _looks_numeric(host: str) -> bool:
    """纯数值写法 (十进制 / 八进制 / 短写 / 十六进制)."""
    if host.lower().startswith("0x"):
        return True
    return bool(host) and all(ch.isdigit() or ch == "." for ch in host)


def _is_canonical_ip(host: str) -> bool:
    try:
        ip_address(host)
    except ValueError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class EgressPolicy:
    """出站目标判定: ``allow_private`` 决定是否接受内网地址, ``max_redirects`` 是逐跳复查的跳数上限."""

    allow_private: bool = False
    max_redirects: int = 5

    async def ensure_allowed(self, url: str) -> None:
        ensure_http_scheme(url)
        if self.allow_private:
            return

        parsed = _split(url)
        host = parsed.hostname
        if not host:
            raise _rejected(url, "URL 缺少主机名")
        # curl 自己解析数值主机: 0177.0.0.1 是八进制、2130706433 是十进制, 与 getaddrinfo 的解释不同,
        # 只按解析结果判定会漏掉这些写法. 因此数值形态必须是规范写法.
        if _looks_numeric(host) and not _is_canonical_ip(host):
            raise _rejected(url, f"非规范的数值主机: {host}")
        try:
            port = parsed.port or _DEFAULT_PORTS[parsed.scheme.lower()]
        except ValueError as exc:
            raise _rejected(url, f"端口非法: {exc}") from exc

        try:
            addresses = await resolve_addresses(host, port)
        except (OSError, UnicodeError) as exc:
            raise _unresolved(url, f"主机解析失败: {exc}") from exc
        if not addresses:
            raise _unresolved(url, "主机解析无结果")

        # 任一地址指向内网就整体拒绝: 双栈主机可能同时给出公网与内网地址, 放行等于交由 curl 选择连接目标.
        for address in addresses:
            if is_internal_address(address):
                raise _rejected(url, f"地址指向内网: {address}", detail="不支持内网地址")
