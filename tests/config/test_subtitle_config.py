"""subtitle 配置节: 默认值、校验与 cookie 归一."""

import pytest
from pydantic import ValidationError

from amane.config import HotSettings, SubtitleConfig, SubtitleSourceConfig
from amane.enums import Language


def _source(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {"id": "avsubtitles", "kind": "avsubtitles", "name": "AVSubtitles"}
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param(_source(cookie="PHPSESSID=a\nb"), id="cookie 含换行"),
        pytest.param(_source(cookie="PHPSESSID=a\rb"), id="cookie 含回车"),
        pytest.param(_source(cookie="PHPSESSID=a\x00b"), id="cookie 含 NUL"),
        pytest.param(_source(cookie="PHPSESSID=a\x1fb"), id="cookie 含单元分隔符"),
        pytest.param(_source(cookie="PHPSESSID=a\x7fb"), id="cookie 含 DEL"),
        pytest.param(_source(cookie="PHPSESSID=a\x1bb"), id="cookie 含 ESC"),
        pytest.param(_source(cookie="PHPSESSID=中"), id="cookie 非 ASCII"),
        pytest.param(_source(cookie="x" * 8193), id="cookie 超长"),
        pytest.param(_source(id="AVSubtitles"), id="id 含大写"),
        pytest.param(_source(id="av subtitles"), id="id 含空格"),
        pytest.param(_source(id=""), id="id 为空"),
        pytest.param(_source(id="subtitlecat", kind="subtitlecat", cookie="PHPSESSID=x"), id="subtitlecat 带 cookie"),
        pytest.param(_source(allow_machine_translated=True), id="avsubtitles 开启机翻兜底"),
        pytest.param(_source(rate_limit=0.09), id="rate_limit 低于下界"),
        pytest.param(_source(cooldown_seconds=-1), id="cooldown_seconds 为负"),
        pytest.param(_source(quota_cooldown_seconds=-1), id="quota 冷却为负"),
        pytest.param(_source(quota_cooldown_seconds=86401), id="quota 冷却越界"),
    ],
)
def test_subtitle_source_config_rejects_invalid(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SubtitleSourceConfig.model_validate(kwargs)


def test_subtitle_source_config_accepts_boundaries() -> None:
    source = SubtitleSourceConfig.model_validate(
        _source(
            cookie="x" * 8192,
            rate_limit=0.1,
            cooldown_seconds=0,
            quota_cooldown_seconds=86400,
        )
    )
    assert source.cookie is not None
    assert len(source.cookie) == 8192


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"sources": [_source(), _source(kind="subtitlecat")]}, id="重复 id"),
        pytest.param({"sources": [_source(id="first"), _source(id="second")]}, id="重复 kind"),
        pytest.param({"sources": [_source(id="custom")]}, id="id 与 kind 不一致"),
        pytest.param({"sources": [_source(unknown_key=True)]}, id="来源未知键"),
        pytest.param({"unknown_key": True}, id="节内未知键"),
        pytest.param({"existing_policy": "merge"}, id="existing_policy 非法"),
        pytest.param({"language_preference": Language.JP}, id="language_preference 非法"),
    ],
)
def test_subtitle_config_rejects_invalid(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SubtitleConfig.model_validate(payload)


def test_subtitle_section_extra_forbid() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        HotSettings.model_validate({"subtitle": {"unknown_key": True}})


def test_subtitle_defaults() -> None:
    cfg = HotSettings().subtitle
    by_id = {s.id: s for s in cfg.sources}
    assert set(by_id) == {"avsubtitles", "subtitlecat"}
    assert by_id["avsubtitles"].enabled is False
    assert by_id["avsubtitles"].allow_download is False
    assert by_id["subtitlecat"].enabled is False
    assert by_id["subtitlecat"].allow_download is True
    assert cfg.translate_foreign_subtitles is False
    assert cfg.language_preference is Language.ZH_CN
    assert cfg.existing_policy == "skip"


def test_cookie_blank_strips_to_none() -> None:
    s = SubtitleSourceConfig(id="avsubtitles", kind="avsubtitles", name="AV", cookie="  PHPSESSID=x  ")
    assert s.cookie == "PHPSESSID=x"
    assert SubtitleSourceConfig(id="avsubtitles", kind="avsubtitles", name="AV", cookie="  ").cookie is None
