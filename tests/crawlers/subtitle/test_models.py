"""字幕域模型、语言归一与中文排序偏好."""

from typing import Literal

import pytest
from pydantic import ValidationError

from amane.crawlers.subtitle.models import (
    SubtitleCandidate,
    SubtitleFile,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSourceError,
    chinese_language_rank,
    normalize_subtitle_language,
)
from amane.enums import Language
from amane.plugins.models import SourceCapability


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("zh", SubtitleLanguage.ZH),
        ("zh-cn", SubtitleLanguage.ZH_CN),
        ("zh_cn", SubtitleLanguage.ZH_CN),
        ("zh-tw", SubtitleLanguage.ZH_TW),
        ("zh_tw", SubtitleLanguage.ZH_TW),
        ("ja", SubtitleLanguage.JA),
        ("jp", SubtitleLanguage.JA),
        ("en", SubtitleLanguage.EN),
        ("ko", SubtitleLanguage.OTHER),
        ("orig", SubtitleLanguage.OTHER),
        ("", SubtitleLanguage.OTHER),
        (" ZH-CN ", SubtitleLanguage.ZH_CN),
        ("ZH_TW", SubtitleLanguage.ZH_TW),
    ],
)
def test_normalize_subtitle_language(raw: str, expected: SubtitleLanguage) -> None:
    assert normalize_subtitle_language(raw) == expected


@pytest.mark.parametrize(
    ("lang", "pref", "rank"),
    [
        (SubtitleLanguage.ZH_CN, Language.ZH_CN, 0),
        (SubtitleLanguage.ZH, Language.ZH_CN, 1),
        (SubtitleLanguage.ZH_TW, Language.ZH_CN, 2),
        (SubtitleLanguage.ZH_TW, Language.ZH_TW, 0),
        (SubtitleLanguage.ZH, Language.ZH_TW, 1),
        (SubtitleLanguage.ZH_CN, Language.ZH_TW, 2),
        (SubtitleLanguage.JA, Language.ZH_CN, None),
        (SubtitleLanguage.EN, Language.ZH_TW, None),
        (SubtitleLanguage.OTHER, Language.ZH_CN, None),
    ],
)
def test_chinese_language_rank(
    lang: SubtitleLanguage,
    pref: Literal[Language.ZH_CN, Language.ZH_TW],
    rank: int | None,
) -> None:
    assert chinese_language_rank(lang, pref) == rank


def test_subtitle_candidate_defaults_and_ref() -> None:
    candidate = SubtitleCandidate(
        source_id="avsubtitles",
        language=SubtitleLanguage.ZH_CN,
        origin=SubtitleOrigin.NATIVE_CHINESE,
        ref={"movie": "/movie1/slug", "subid": "2"},
    )
    assert candidate.fmt == "srt"
    assert candidate.raw_language == ""
    assert candidate.title == ""
    assert candidate.score is None
    assert candidate.ref == {"movie": "/movie1/slug", "subid": "2"}


def test_subtitle_candidate_rejects_non_srt_format() -> None:
    with pytest.raises(ValidationError):
        SubtitleCandidate.model_validate(
            {
                "source_id": "subtitlecat",
                "language": "en",
                "origin": "native_foreign",
                "ref": {},
                "fmt": "vtt",
            }
        )


def test_subtitle_candidate_rejects_unknown_language() -> None:
    with pytest.raises(ValidationError):
        SubtitleCandidate.model_validate(
            {
                "source_id": "subtitlecat",
                "language": "klingon",
                "origin": "native_foreign",
                "ref": {},
            }
        )


def test_subtitle_file_carries_name_and_text() -> None:
    subtitle = SubtitleFile(name="abc-zh.srt", text="1\n00:00:01,000 --> 00:00:02,000\n你好\n")
    assert subtitle.name == "abc-zh.srt"
    assert "你好" in subtitle.text


def test_subtitle_error_hierarchy() -> None:
    assert issubclass(SubtitleSourceError, Exception)
    assert issubclass(SubtitleQuotaExceededError, SubtitleSourceError)


def test_source_capability_has_subtitle_source() -> None:
    assert SourceCapability.SUBTITLE_SOURCE == "subtitle_source"
