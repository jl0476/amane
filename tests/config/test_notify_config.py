"""notifications 配置节: 校验、默认值与 HotSettings 注册."""

import pytest
from pydantic import ValidationError

from amane.config.manager import HotSettings, NotificationEndpoint, NotificationsConfig


@pytest.mark.parametrize(
    ("patch", "expect_error"),
    [
        pytest.param({"url": ""}, True, id="url 为空"),
        pytest.param({"url": "   "}, True, id="url 空白"),
        pytest.param({"method": "DELETE"}, True, id="method 白名单外"),
        pytest.param({"body_template": "{{ number +++ }"}, True, id="body 模板语法错误"),
        pytest.param({"url": "https://example.com/hook", "body_template": "{{ number }}"}, False, id="合法模板"),
        pytest.param(
            {"url": "https://example.com/hook", "method": "GET", "body_template": None}, False, id="GET 无 body"
        ),
    ],
)
def test_endpoint_validation(patch: dict, expect_error: bool) -> None:
    values = {"url": "https://example.com/hook", "body_template": None}
    values.update(patch)
    if expect_error:
        with pytest.raises(ValueError):
            NotificationEndpoint(**values)
    else:
        endpoint = NotificationEndpoint(**values)
        assert endpoint.url == values["url"].strip()


def test_notifications_defaults() -> None:
    config = NotificationsConfig()
    assert config.enabled is False
    assert config.endpoints == []


def test_hot_settings_registers_notifications() -> None:
    settings = HotSettings()
    assert settings.notifications.enabled is False
    settings.notifications.enabled = True
    endpoint = NotificationEndpoint(name="feishu", url="https://open.feishu.cn/hook")
    endpoint.events = {"failed"}
    settings.notifications.endpoints = [endpoint]
    assert settings.notifications.endpoints[0].events == {"failed"}


def test_events_rejects_unknown_value() -> None:
    """events 只收 finished / failed; 构造期即拒绝 (赋值期 Pydantic 默认不校验)."""
    with pytest.raises(ValueError):
        NotificationEndpoint.model_validate({"url": "https://example.com", "events": ["crashed"]})


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        pytest.param(
            {"notifications": {"enabled": True, "endpoint": [{"url": "https://e.com"}]}},
            "notifications.endpoint",
            id="节内键名拼错",
        ),
        pytest.param(
            {"notifications": {"enabled": True, "endpoints": [{"url": "https://e.com", "body_templat": "x"}]}},
            "body_templat",
            id="端点键名拼错",
        ),
        pytest.param(
            {"notifications": {"enabled": True, "endpoints": [{"url": "https://e.com", "event": ["failed"]}]}},
            "event",
            id="event 单数拼错",
        ),
    ],
)
def test_unknown_notification_key_rejected(payload: dict, match: str) -> None:
    """两节均 extra=forbid: 拼错键名须显式报错, 不能静默回退到默认值 (N-03)."""
    with pytest.raises(ValidationError, match=match):
        HotSettings.model_validate(payload)
