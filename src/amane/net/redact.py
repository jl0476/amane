"""代理地址脱敏: 代理串里的 userinfo 是凭据, 不得原样落日志.

置于 net 层是因为**两处**都要用它: 出站栈 (``net/http.py``) 与浏览器池 (``net/browser.py``),
而 net 不得反向依赖 observability. observability 侧的 ``redact_proxy`` 由此下沉而来,
两者是同一份实现 —— 代理串会出现在多处日志里, 留两份实现迟早有一处漏.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

REDACTION_PLACEHOLDER = "***"
"""无法解析时的占位形态. 脱敏不得抛错, 也不得回退成原串 —— 原串含口令."""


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
        return REDACTION_PLACEHOLDER
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def redact_proxy_in_message(message: str, proxy: str | None) -> str:
    """把错误原文里的代理地址换成脱敏形态.

    libcurl 的报错会**原样回显**代理串 (``Unsupported proxy syntax in '<代理>'``), 而代理的
    userinfo 里常是口令 —— 直接落进日志即等于把凭据写盘.

    只做字符串替换, 不解析代理: 原文里的代理串未必是合法 URL (libcurl 正是因此才报错),
    按原串精确替换才对得上. 替换目标用脱敏后的形态 —— 保留 host/port 供排障.
    """
    if not proxy or proxy not in message:
        return message
    safe = redact_proxy(proxy)
    if safe == proxy:
        # 脱敏后与原串相同 (即脱敏没能剥掉 userinfo) —— 宁可整段替换, 也不留原串.
        safe = REDACTION_PLACEHOLDER
    return message.replace(proxy, safe)
