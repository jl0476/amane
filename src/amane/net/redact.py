"""代理地址脱敏: 代理串里的 userinfo 是凭据, 不得原样落日志.

置于 net 层是因为**两处**都要用它: 出站栈 (``net/http.py``) 与浏览器池 (``net/browser.py``),
而 net 不得反向依赖 observability. observability 侧的 ``redact_proxy`` 由此下沉而来,
两者是同一份实现 —— 代理串会出现在多处日志里, 留两份实现迟早有一处漏.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

REDACTION_PLACEHOLDER = "***"
"""无法解析时的占位形态. 脱敏不得抛错, 也不得回退成原串 —— 原串含口令."""

_USERINFO_RE = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<userinfo>[^/?#\s]*@)")
"""URL 里的 userinfo 形态 (``scheme://user:pass@``) —— 那部分是凭据.

userinfo 段到**最后一个** ``@`` 为止 (RFC 3986: authority 里分隔 userinfo 与 host 的是最后一个
``@``), 且不含路径 / 查询串 / 片段的分隔符与空白 —— 否则消息里的裸 ``@`` (邮箱、时间戳) 会被误伤.
只剥到第一个会留下口令的尾巴 (口令含 ``@`` 时), 故必须是贪婪匹配.
"""


def redact_proxy(proxy: str) -> str:
    """剥离代理 URL 中的 userinfo, 保留 scheme/host/port/path.

    脱敏是只读展示变换, 任何配置能保存的字符串都不得令其抛错: ``urlsplit`` 拒绝的 netloc
    (全角冒号 / 未闭合 IPv6) 与非法端口一律回退为占位符 —— 否则 ``Recorder.begin`` 会抛错,
    **所有**任务都失去记录 (含根本不走代理的任务).

    ``hostname`` 为空时**不能**原样返回: 那条分支的输入仍可能带 userinfo (如
    ``http://user:pass@``), 原样返回等于把口令交出去.
    """
    try:
        parts = urlsplit(proxy)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return REDACTION_PLACEHOLDER
    if not host:
        # "http://user:pass@" 这类输入 host 解析为空但 userinfo 仍可能带凭据, 原样返回等于把口令交出去.
        return REDACTION_PLACEHOLDER
    # netloc 保真重组: hostname 属性会剥掉 IPv6 的方括号, 直接用 host 拼会产出非法地址
    # ("socks5://::1:1080"). 剥 userinfo 只取 "@" 之后的 authority, 其余形态原样保留.
    userinfo, sep, authority = parts.netloc.rpartition("@")
    if not (sep and userinfo):
        return proxy
    return urlunsplit((parts.scheme, authority, parts.path, parts.query, parts.fragment))


def redact_proxy_marked(proxy: str) -> str:
    """同 :func:`redact_proxy`, 但 userinfo 位置保留占位符: 配置导出的读者需要看出「这里有凭据被抹了」.

    剥掉 userinfo 会得到另一个合法地址, 读 config.hot.json 的人会以为那就是原配置; 占位形式
    只用于只读展示, 不回写配置.
    """
    try:
        parts = urlsplit(proxy)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return REDACTION_PLACEHOLDER
    if not host:
        return REDACTION_PLACEHOLDER
    userinfo, sep, _ = parts.netloc.rpartition("@")
    marked = f"{REDACTION_PLACEHOLDER}@" if sep and userinfo else ""
    netloc = marked + (host if port is None else f"{host}:{port}")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _strip_userinfo(message: str) -> str:
    """把消息里所有 ``scheme://userinfo@`` 的 userinfo 段剥掉.

    **无条件**执行: 不依赖消息里是否原样出现了配置里的代理串. libcurl 报错时可能回显的是
    **解码后**的代理串 (口令里的 ``%40`` 已解成 ``@``), 与原串并不逐字相同 —— 只做"原串命中
    才替换"就会漏掉这种形态. 契约是"凡打印代理串的地方一律脱敏", 而代理串本身就是凭据,
    因此这里对消息里出现的**任何** userinfo 形态一律剥掉.
    """

    def _replace(match: re.Match[str]) -> str:
        return match.group("scheme")

    return _USERINFO_RE.sub(_replace, message)


def redact_proxy_in_message(message: str, proxy: str | None) -> str:
    """把错误原文里的代理地址换成脱敏形态.

    libcurl 的报错会**回显**代理串 (``Unsupported proxy syntax in '<代理>'``), 而代理的
    userinfo 里常是口令 —— 直接落进日志即等于把凭据写盘.

    两道并用: 先把配置里的代理串**精确替换**成脱敏形态 (保留 host/port 供排障), 再**无条件**
    剥掉消息里剩余的 ``scheme://userinfo@`` 形态 —— 后者兜住"回显与原串不逐字相同"的情形
    (如口令里的 ``%40`` 被 libcurl 解码成 ``@``), 不依赖原串逐字出现.
    """
    if proxy and proxy in message:
        safe = redact_proxy(proxy)
        if safe == proxy:
            # 脱敏后与原串相同 (即脱敏没能剥掉 userinfo) —— 宁可整段替换, 也不留原串.
            safe = REDACTION_PLACEHOLDER
        message = message.replace(proxy, safe)
    return _strip_userinfo(message)
