"""redact_hot 表测试."""

import pytest

from amane.observability.models import REDACTION_PLACEHOLDER
from amane.observability.redact import (
    hot_slice_for_task,
    needs_secrets_file,
    redact_dsn,
    redact_hook_url,
    redact_hot,
    redact_proxy,
)


def test_hot_slice_scrape_drops_noise():
    full = {
        "scraping": {"a": 1},
        "network": {"b": 2},
        "llm": {},
        "r18": {},
        "plugins": {},
        "watcher": {"x": 1},
        "worker": {"y": 1},
        "logging": {"level": "INFO"},
        "sr": {},
    }
    assert set(hot_slice_for_task(full, "scrape").keys()) == {"scraping", "network", "llm", "r18", "plugins"}


@pytest.mark.parametrize(
    ("dump", "expected"),
    [
        ({"scraping": {"site_config": {"javdb": {"cookie": {}}}}, "llm": {}, "network": {}, "r18": {}}, False),
        ({"scraping": {"site_config": {"javdb": {"cookie": {"a": "b"}}}}, "llm": {}, "network": {}, "r18": {}}, True),
        ({"scraping": {"site_config": {}}, "llm": {"api_key": "k"}, "network": {}, "r18": {}}, True),
        (
            {"scraping": {"site_config": {}}, "llm": {}, "network": {}, "r18": {}, "media_server": {"api_key": "m"}},
            True,
        ),
        (
            {"scraping": {"site_config": {}}, "llm": {}, "network": {}, "r18": {}, "media_server": {"api_key": None}},
            False,
        ),
        ({"scraping": {"site_config": {}}, "llm": {}, "network": {}, "r18": {"dsn": "postgresql://u:p@h/db"}}, True),
        ({"scraping": {"site_config": {}}, "llm": {}, "network": {}, "r18": {"read_password": "default"}}, False),
        ({"plugins": {"acme.fake": {"config": {"api_token": "secret"}}}}, True),
    ],
)
def test_needs_secrets_file(dump: dict, expected: bool):
    assert needs_secrets_file(dump) is expected


@pytest.mark.parametrize(
    ("input_hot", "assertions"),
    [
        pytest.param(
            {
                "scraping": {
                    "site_config": {
                        "javdb": {"cookie": {"session": "secret", "dv": "1"}, "api_token": None},
                    }
                }
            },
            lambda out: (
                out["scraping"]["site_config"]["javdb"]["cookie"] == {"session": "***", "dv": "***"}
                and out["scraping"]["site_config"]["javdb"]["api_token"] is None
            ),
            id="cookie-values-redacted-keys-kept",
        ),
        pytest.param(
            {"scraping": {"site_config": {"theporndb": {"cookie": {}, "api_token": "tok_abc"}}}},
            lambda out: out["scraping"]["site_config"]["theporndb"]["api_token"] == REDACTION_PLACEHOLDER,
            id="api-token-redacted",
        ),
        pytest.param(
            {"scraping": {"site_config": {"javdb": {"cookie": {}}}}},
            lambda out: out["scraping"]["site_config"]["javdb"]["cookie"] == {},
            id="empty-cookie-unchanged",
        ),
        pytest.param(
            {"llm": {"api_key": "sk-live", "enabled": True}},
            lambda out: out["llm"]["api_key"] == REDACTION_PLACEHOLDER and out["llm"]["enabled"] is True,
            id="llm-api-key",
        ),
        pytest.param({"llm": {"api_key": None}}, lambda out: out["llm"]["api_key"] is None, id="llm-api-key-null"),
        pytest.param(
            {"media_server": {"kind": "jellyfin", "url": "http://media.local", "api_key": "live"}},
            lambda out: (
                out["media_server"]["api_key"] == REDACTION_PLACEHOLDER
                and out["media_server"]["url"] == "http://media.local"
            ),
            id="media-server-api-key",
        ),
        pytest.param(
            {"network": {"proxy": "socks5://user:pass@127.0.0.1:7890"}},
            lambda out: out["network"]["proxy"] == "socks5://127.0.0.1:7890",
            id="proxy-strip-userinfo",
        ),
        pytest.param(
            {"network": {"proxy": "http://127.0.0.1:8080"}},
            lambda out: out["network"]["proxy"] == "http://127.0.0.1:8080",
            id="proxy-no-userinfo",
        ),
        pytest.param({"network": {"proxy": None}}, lambda out: out["network"]["proxy"] is None, id="proxy-null"),
        pytest.param(
            {
                "r18": {
                    "dsn": "postgresql://admin:s3cret@db:5432/postgres",
                    "read_password": "ro_pass",
                }
            },
            lambda out: (
                out["r18"]["read_password"] == REDACTION_PLACEHOLDER
                and "***" in out["r18"]["dsn"]
                and "s3cret" not in out["r18"]["dsn"]
            ),
            id="r18-dsn-and-password",
        ),
        pytest.param(
            {"plugins": {"acme.fake": {"config": {"api_token": "secret", "endpoint": "https://example.test"}}}},
            lambda out: (
                out["plugins"]["acme.fake"]["config"]["api_token"] == REDACTION_PLACEHOLDER
                and out["plugins"]["acme.fake"]["config"]["endpoint"] == "https://example.test"
            ),
            id="plugin-secret",
        ),
    ],
)
def test_redact_hot(input_hot: dict, assertions):
    out = redact_hot(input_hot)
    assert assertions(out)


def test_redact_hot_does_not_mutate_input():
    original = {
        "scraping": {"site_config": {"javdb": {"cookie": {"a": "b"}, "api_token": "t"}}},
        "llm": {"api_key": "k"},
    }
    redact_hot(original)
    assert original["scraping"]["site_config"]["javdb"]["cookie"]["a"] == "b"
    assert original["llm"]["api_key"] == "k"


@pytest.mark.parametrize(
    ("proxy", "expected"),
    [
        ("socks5://u:p@host:1", "socks5://host:1"),
        ("http://host", "http://host"),
        ("http://user@host:80/path", "http://host:80/path"),
        pytest.param("http://u:p@host：8080", REDACTION_PLACEHOLDER, id="全角冒号"),
        pytest.param("http://u:p@host:99999", REDACTION_PLACEHOLDER, id="端口越界"),
        pytest.param("http://[::1/x", REDACTION_PLACEHOLDER, id="IPv6 未闭合"),
    ],
)
def test_redact_proxy(proxy: str, expected: str):
    """O-15 回归: 脱敏不得抛错 —— 否则 Recorder.begin 失败, **所有**任务丢记录."""
    assert redact_proxy(proxy) == expected


def test_redact_dsn_hides_password():
    assert "secret" not in redact_dsn("postgresql://u:secret@localhost/db")
    assert "localhost" in redact_dsn("postgresql://u:secret@localhost/db")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("https://open.feishu.cn/open-apis/bot/v2/hook/SECRET", "https://open.feishu.cn***", id="常规"),
        pytest.param("https://user:pass@hooks.example.com/p/SECRET", "https://hooks.example.com***", id="剔 userinfo"),
        pytest.param("https://open.feishu.cn:8443/p/SECRET", "https://open.feishu.cn:8443***", id="保留合法端口"),
        pytest.param("https://open.feishu.cn:99999/p/SECRET", REDACTION_PLACEHOLDER, id="端口越界"),
        pytest.param("http://host:8o80/p/SECRET", REDACTION_PLACEHOLDER, id="端口非数字"),
        pytest.param("not a url", REDACTION_PLACEHOLDER, id="非 URL"),
    ],
)
def test_redact_hook_url_tolerates_malformed_ports(url: str, expected: str) -> None:
    """P2-04 回归: 脱敏是只读展示变换, 任何配置接受的字符串都不得抛错.

    `urlsplit` 拒绝的 netloc 与非法端口 (配置层不校验) 一律回退为占位符 —— 否则
    `Recorder.begin` 会在 `redact_hot` 抛 ValueError, 非 SCRAPE 任务丢记录并泄漏日志 handler.
    """
    assert redact_hook_url(url) == expected


class TestSiteProxyRedaction:
    """站点代理的 userinfo 是凭据, 与全局代理同样处理.

    ``redact_hot`` 此前只处理 ``network["proxy"]``, 漏了 ``scraping.site_config[*]["proxy"]``
    —— 站点代理的口令因此明文进 ``config.hot.json``, 并随**默认**导出 zip 分发.
    """

    _SECRET = "http://user:SITE-SECRET-PW@site.proxy.example.com:3128"

    def test_site_proxy_userinfo_stripped(self):
        original = {
            "scraping": {"site_config": {"dmm": {"proxy": self._SECRET}}},
            "network": {"proxy": "http://user:GLOBAL-SECRET-PW@proxy.corp.example.com:8080"},
        }

        redacted = redact_hot(original)

        site_proxy = redacted["scraping"]["site_config"]["dmm"]["proxy"]
        assert "SITE-SECRET-PW" not in site_proxy
        assert site_proxy == "http://site.proxy.example.com:3128"
        # 全局代理仍照旧脱敏
        assert "GLOBAL-SECRET-PW" not in redacted["network"]["proxy"]

    def test_site_proxy_without_userinfo_untouched(self):
        """不带 userinfo 的站点代理不是凭据, 不必改写."""
        original = {"scraping": {"site_config": {"dmm": {"proxy": "http://127.0.0.1:1080"}}}}

        redacted = redact_hot(original)

        assert redacted["scraping"]["site_config"]["dmm"]["proxy"] == "http://127.0.0.1:1080"

    def test_site_proxy_triggers_secrets_file(self):
        """站点代理带口令时也要触发旁路密文 —— 否则默认导出的 zip 里带着明文."""
        original = {"scraping": {"site_config": {"dmm": {"proxy": self._SECRET}}}}

        assert needs_secrets_file(original) is True

    def test_site_proxy_without_userinfo_does_not_trigger_secrets(self):
        original = {"scraping": {"site_config": {"dmm": {"proxy": "http://127.0.0.1:1080"}}}}

        assert needs_secrets_file(original) is False

    def test_redact_hot_does_not_mutate_input(self):
        """脱敏是只读展示变换 —— 原对象不得被改."""
        original = {"scraping": {"site_config": {"dmm": {"proxy": self._SECRET}}}}

        redact_hot(original)

        assert original["scraping"]["site_config"]["dmm"]["proxy"] == self._SECRET

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://host:1080/p@q",
            "http://host:1080?q=a@b",
            "http://host:1080#a@b",
            "http://host:1080/p?q=a@b",
        ],
    )
    def test_at_sign_outside_authority_is_not_a_credential(self, proxy: str):
        """路径 / 查询串 / 片段里的 ``@`` 不是凭据 —— 不该触发旁路密文.

        钉住这条语义: 只在 authority 段里找 ``@``, 而不是整串找. 误判成凭据会**多写一份**
        明文配置 (方向保守, 但属存储冗余).
        """
        original = {"scraping": {"site_config": {"dmm": {"proxy": proxy}}}}

        assert needs_secrets_file(original) is False

    @pytest.mark.parametrize(
        "proxy",
        [
            "http://user@host:1080",
            "http://user:pass@host:1080",
            "socks5://user:pass@host:1080",
        ],
    )
    def test_at_sign_in_authority_is_a_credential(self, proxy: str):
        """authority 段里的 ``@`` 是 userinfo —— 触发旁路密文."""
        original = {"scraping": {"site_config": {"dmm": {"proxy": proxy}}}}

        assert needs_secrets_file(original) is True
