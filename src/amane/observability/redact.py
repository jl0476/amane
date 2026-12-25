"""HotSettings 脱敏与任务记录用配置切片."""

from __future__ import annotations

from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.engine.url import make_url

from ..net.redact import redact_proxy as net_redact_proxy
from ..net.redact import redact_proxy_marked as net_redact_proxy_marked
from .models import REDACTION_PLACEHOLDER

# scrape 回放只需这些 section; watcher/worker/logging/sr 对解析无贡献
_SCRAPE_HOT_KEYS: tuple[str, ...] = ("scraping", "network", "llm", "r18", "plugins")


def hot_slice_for_task(hot_dump: dict[str, Any], task_type: str) -> dict[str, Any]:
    """去掉与回放无关的噪声 section."""
    if task_type == "scrape":
        return {k: deepcopy(hot_dump[k]) for k in _SCRAPE_HOT_KEYS if k in hot_dump}
    drop = {"watcher", "worker", "logging"}
    return {k: deepcopy(v) for k, v in hot_dump.items() if k not in drop}


def _proxy_has_userinfo(proxy: str) -> bool:
    """代理串里是否带 userinfo (``user:pass@host``) —— 那部分是凭据.

    只看 ``@`` 出现在 authority 段里: 路径、查询串与片段中的 ``@`` (如 ``http://h/p@q``、
    ``http://h?q=a@b``) 不是凭据.
    """
    after_scheme = proxy.split("://", 1)[-1]
    authority = after_scheme.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    return "@" in authority


def needs_secrets_file(hot_dump: dict[str, Any]) -> bool:
    """默认 r18 密码不算需旁路保存的明文密钥."""
    scraping = hot_dump.get("scraping")
    if isinstance(scraping, dict):
        site_config = scraping.get("site_config")
        if isinstance(site_config, dict):
            for site_cfg in site_config.values():
                if not isinstance(site_cfg, dict):
                    continue
                if site_cfg.get("cookie") or site_cfg.get("api_token"):
                    return True
                # 站点代理的 userinfo 与全局代理一样是凭据: 触发旁路密文, 否则默认导出
                # 的 zip 里带着明文口令.
                if site_cfg.get("proxy") and _proxy_has_userinfo(str(site_cfg["proxy"])):
                    return True
    llm = hot_dump.get("llm")
    if isinstance(llm, dict) and llm.get("api_key"):
        return True
    agent = hot_dump.get("agent")
    if isinstance(agent, dict) and agent.get("api_key"):
        return True
    media_server = hot_dump.get("media_server")
    if isinstance(media_server, dict) and media_server.get("api_key"):
        return True
    network = hot_dump.get("network")
    if isinstance(network, dict) and network.get("proxy") and _proxy_has_userinfo(str(network["proxy"])):
        return True
    r18 = hot_dump.get("r18")
    if isinstance(r18, dict) and r18.get("dsn"):
        return True

    subtitle = hot_dump.get("subtitle")
    if isinstance(subtitle, dict):
        sources = subtitle.get("sources")
        if isinstance(sources, list):
            for source in sources:
                if isinstance(source, dict) and source.get("cookie"):
                    return True

    notifications = hot_dump.get("notifications")
    if isinstance(notifications, dict):
        for endpoint in notifications.get("endpoints") or []:
            if isinstance(endpoint, dict) and (endpoint.get("url") or endpoint.get("headers")):
                return True

    plugins = hot_dump.get("plugins")
    if isinstance(plugins, dict):
        for plugin in plugins.values():
            if isinstance(plugin, dict) and _has_secret_value(plugin.get("config")):
                return True
    return False


def redact_hot(data: dict[str, Any]) -> dict[str, Any]:
    """返回 HotSettings model_dump 的脱敏副本.

    空值保持 null/{}; 有值的密钥类字段替换为 ``***``.
    """
    out = deepcopy(data)

    scraping = out.get("scraping")
    if isinstance(scraping, dict):
        site_config = scraping.get("site_config")
        if isinstance(site_config, dict):
            for site_cfg in site_config.values():
                if not isinstance(site_cfg, dict):
                    continue
                cookie = site_cfg.get("cookie")
                if isinstance(cookie, dict) and cookie:
                    site_cfg["cookie"] = dict.fromkeys(cookie, REDACTION_PLACEHOLDER)
                if site_cfg.get("api_token"):
                    site_cfg["api_token"] = REDACTION_PLACEHOLDER
                # 站点代理的 userinfo 里常是口令, 与全局代理同样处理.
                if site_cfg.get("proxy"):
                    site_cfg["proxy"] = net_redact_proxy_marked(str(site_cfg["proxy"]))

    subtitle = out.get("subtitle")
    if isinstance(subtitle, dict):
        sources = subtitle.get("sources")
        if isinstance(sources, list):
            for source in sources:
                if isinstance(source, dict) and source.get("cookie"):
                    source["cookie"] = REDACTION_PLACEHOLDER

    llm = out.get("llm")
    if isinstance(llm, dict) and llm.get("api_key"):
        llm["api_key"] = REDACTION_PLACEHOLDER

    media_server = out.get("media_server")
    if isinstance(media_server, dict) and media_server.get("api_key"):
        media_server["api_key"] = REDACTION_PLACEHOLDER

    agent = out.get("agent")
    if isinstance(agent, dict) and agent.get("api_key"):
        agent["api_key"] = REDACTION_PLACEHOLDER

    network = out.get("network")
    if isinstance(network, dict) and network.get("proxy"):
        network["proxy"] = net_redact_proxy_marked(str(network["proxy"]))

    r18 = out.get("r18")
    if isinstance(r18, dict):
        if r18.get("read_password"):
            r18["read_password"] = REDACTION_PLACEHOLDER
        if r18.get("dsn"):
            r18["dsn"] = redact_dsn(str(r18["dsn"]))

    plugins = out.get("plugins")
    if isinstance(plugins, dict):
        for plugin in plugins.values():
            if isinstance(plugin, dict):
                plugin["config"] = _redact_secret_values(plugin.get("config"))

    notifications = out.get("notifications")
    if isinstance(notifications, dict):
        for endpoint in notifications.get("endpoints") or []:
            if not isinstance(endpoint, dict):
                continue
            # webhook URL 的路径段即凭据 (飞书 hook id): 只保留 scheme+host.
            if endpoint.get("url"):
                endpoint["url"] = redact_hook_url(str(endpoint["url"]))
            headers = endpoint.get("headers")
            if isinstance(headers, dict) and headers:
                endpoint["headers"] = dict.fromkeys(headers, REDACTION_PLACEHOLDER)

    return out


# proxy 也在此列: 代理地址带 userinfo 时本身就是凭据.
_SECRET_KEY_PARTS = ("api_key", "apikey", "token", "secret", "password", "cookie", "credential", "dsn", "proxy")


def _is_secret_key(key: object) -> bool:
    normalized = str(key).lower().replace("-", "_")
    return any(part in normalized for part in _SECRET_KEY_PARTS)


def _has_secret_value(value: object, *, key: object | None = None) -> bool:
    if key is not None and _is_secret_key(key):
        return bool(value)
    if isinstance(value, dict):
        return any(_has_secret_value(v, key=k) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_secret_value(v) for v in value)
    return False


def _redact_secret_values(value: object, *, key: object | None = None) -> object:
    if key is not None and _is_secret_key(key):
        return REDACTION_PLACEHOLDER if value else value
    if isinstance(value, dict):
        return {key: _redact_secret_values(item, key=key) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_secret_values(item) for item in value]
    return value


def redact_proxy(proxy: str) -> str:
    """剥离 proxy URL 中的 userinfo, 保留 scheme/host/port/path.

    实现已下沉到 ``net/redact.py``: 代理串会出现在出站栈与浏览器池的日志里, 留两份实现
    迟早有一处漏. net 不得反向依赖 observability, 故由 net 侧持有实现, 此处转出.
    """
    return net_redact_proxy(proxy)


def redact_dsn(dsn: str) -> str:
    try:
        return make_url(dsn).render_as_string(hide_password=True)
    except Exception:
        return REDACTION_PLACEHOLDER


def redact_hook_url(url: str) -> str:
    """通知端点 URL 脱敏: 保留 scheme+hostname(+port), 路径与查询串整体替换 (路径段即凭据).

    userinfo 一并剔除: `user:pass@host` 的密码同样是凭据. 脱敏是只读展示变换,
    任何配置能接受的字符串都不得令其抛错: `urlsplit` 拒绝的 netloc (全角冒号 / 未闭合
    IPv6) 与非法端口 (越界 / 非数字) 一律回退为占位符.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return REDACTION_PLACEHOLDER
    if host is None:
        return REDACTION_PLACEHOLDER
    netloc = host if port is None else f"{host}:{port}"
    suffix = f"{parts.path}?{parts.query}" if parts.query else parts.path
    return f"{parts.scheme}://{netloc}{REDACTION_PLACEHOLDER}" if suffix else f"{parts.scheme}://{netloc}"
