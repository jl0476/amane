"""代理脱敏: 错误原文里的代理串不得带出口令."""

import pytest

from amane.net.redact import redact_proxy, redact_proxy_in_message, redact_proxy_marked


class TestRedactProxyInMessage:
    """错误原文的脱敏不得依赖"原串逐字出现"这个外部假设.

    libcurl 报错时可能回显的是**解码后**的代理串 (口令里的 ``%40`` 已解成 ``@``), 与配置里的
    原串并不逐字相同 —— 只做"原串命中才替换"就会漏掉这种形态.
    """

    def test_exact_match_is_redacted(self):
        raw = "curl: (5) Unsupported proxy syntax in 'http://user:pa ss@host:1080': Bad hostname."
        safe = redact_proxy_in_message(raw, "http://user:pa ss@host:1080")

        assert "pa ss" not in safe
        assert "host:1080" in safe

    def test_userinfo_stripped_even_when_proxy_absent(self):
        """原串不在消息里时, 消息里的 userinfo 仍要剥掉."""
        raw = "curl: (7) Failed to connect to x over proxy http://user:SECRET-PW@host:1080"

        safe = redact_proxy_in_message(raw, None)

        assert "SECRET-PW" not in safe
        assert "host:1080" in safe

    def test_userinfo_stripped_when_echoed_form_differs(self):
        """回显的串与原串不逐字相同 (口令已解码) 时也要剥掉.

        这是"契约不成立"的那一半: 依赖原串逐字命中就会漏.
        """
        raw = "curl: (7) Failed to connect to x over proxy http://user:p@ss@host:1080"

        safe = redact_proxy_in_message(raw, "http://user:p%40ss@host:1080")

        assert "p@ss" not in safe
        assert "SECRET" not in safe

    def test_userinfo_stripped_to_the_last_at_sign(self):
        """userinfo 段到**最后一个** ``@`` 为止 (RFC 3986).

        口令里带 ``@`` 时, 分隔 userinfo 与 host 的是最后一个 ``@`` —— 只剥到第一个会留下
        口令的尾巴 (如 ``user:p@ss@host`` 被剥成 ``ss@host``, 口令仍在).
        """
        raw = "curl: (7) Failed to connect to x over proxy http://user:p@ss@host:1080"

        safe = redact_proxy_in_message(raw, None)

        assert safe == "curl: (7) Failed to connect to x over proxy http://host:1080"
        assert "@" not in safe

    def test_at_sign_outside_authority_untouched(self):
        """裸 ``@`` (邮箱、时间戳) 不是凭据, 不能被误伤."""
        raw = "curl: (7) Failed to connect to x; contact admin@example.com for help"

        safe = redact_proxy_in_message(raw, None)

        assert "admin@example.com" in safe

    def test_path_at_sign_untouched(self):
        """路径里的 ``@`` 不是凭据."""
        raw = "curl: (7) Failed to connect to x over proxy http://host:1080/p@q"

        safe = redact_proxy_in_message(raw, None)

        assert "http://host:1080/p@q" in safe

    def test_fragment_at_sign_not_treated_as_userinfo(self):
        """片段里的 ``@`` 不是 userinfo —— 剥它会把整条消息改坏.

        userinfo 段排除 ``#`` (片段分隔符), 故 ``http://host:1080#a@b`` 必须原样保留;
        若字符类漏了 ``#``, 匹配会一路吃到末尾, 把消息截成 ``http://b``.
        """
        raw = "curl: (7) Failed to connect to x over proxy http://host:1080#a@b"

        safe = redact_proxy_in_message(raw, None)

        assert safe == raw

    def test_userinfo_stripped_even_when_password_contains_hash(self):
        """口令含 ``#`` 时也要剥掉 userinfo.

        正则的 userinfo 字符类排除了 ``#`` (它是片段分隔符), 故这一形态要靠**原串精确替换**
        那道兜住 —— 断言输出里不得残留口令.
        """
        raw = "curl: (5) Unsupported proxy syntax in 'http://user:pa#ss@host:1080': Bad hostname."

        safe = redact_proxy_in_message(raw, "http://user:pa#ss@host:1080")

        assert "pa#ss" not in safe

    @pytest.mark.parametrize("scheme", ["http", "https", "socks5", "socks5h", "socks4"])
    def test_userinfo_stripped_for_every_proxy_scheme(self, scheme: str):
        """各代理协议的 userinfo 都要剥掉 —— 不能只覆盖 http."""
        raw = f"curl: (7) Failed to connect to x over proxy {scheme}://user:SECRET-PW@host:1080"

        safe = redact_proxy_in_message(raw, None)

        assert "SECRET-PW" not in safe
        assert "host:1080" in safe

    @pytest.mark.parametrize("scheme", ["http", "socks5", "socks4"])
    def test_host_and_port_survive_redaction(self, scheme: str):
        """脱敏只剥 userinfo —— host 与端口要留着供排障."""
        raw = f"curl: (7) Failed to connect to x over proxy {scheme}://user:SECRET-PW@host.example:1080"

        safe = redact_proxy_in_message(raw, None)

        assert f"{scheme}://host.example:1080" in safe
        assert "SECRET-PW" not in safe


class TestRedactProxy:
    def test_strips_userinfo(self):
        assert redact_proxy("http://user:pass@host:1080") == "http://host:1080"

    def test_unparsable_falls_back_to_placeholder(self):
        """脱敏不得抛错, 也不得回退成原串 —— 原串含口令."""
        assert redact_proxy("http://user:pass@host：8080") == "***"

    def test_empty_host_falls_back_to_placeholder(self):
        """该分支的输入仍可能带 userinfo, 原样返回等于把口令交出去."""
        assert redact_proxy("http://user:pass@") == "***"

    def test_invalid_port_still_strips_userinfo(self):
        """非法端口不触发占位符: hostname 可解析, 走 netloc 保真重组, 凭据照样剥掉."""
        assert redact_proxy("http://user:pass@host:abc") == "http://host:abc"

    def test_marked_invalid_port_falls_back_to_placeholder(self):
        """marked 变体按端口重组 netloc, 端口不可解析时整体占位."""
        assert redact_proxy_marked("http://user:pass@host:abc") == "***"

    def test_marked_keeps_host_and_port(self):
        assert redact_proxy_marked("http://user:pass@host:1080") == "http://***@host:1080"
