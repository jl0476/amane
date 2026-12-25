"""SubtitleSource 基类默认 ``validate_ref`` 与内置源的 ref 校验契约."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast

import pytest

from amane.config import SubtitleSourceConfig
from amane.crawlers.subtitle.avsubtitles import AVSubtitlesSource
from amane.crawlers.subtitle.base import SubtitleSource
from amane.crawlers.subtitle.models import (
    SubtitleCandidate,
    SubtitleFile,
    SubtitleSourceError,
)
from amane.crawlers.subtitle.subtitlecat import SubtitleCatSource

if TYPE_CHECKING:
    from amane.net.http import WebClient


class _MinimalSource(SubtitleSource):
    """只实现 search/download 的最小假源, 验证基类默认 ``validate_ref`` 非抽象."""

    async def search(self, number: str) -> list[SubtitleCandidate]:
        return []

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        raise AssertionError("unused")


def _config(kind: Literal["avsubtitles", "subtitlecat"]) -> SubtitleSourceConfig:
    return SubtitleSourceConfig(id=kind, kind=kind, name=kind, rate_limit=100.0)


def test_base_validate_ref_default_returns_ref() -> None:
    source = _MinimalSource(cast("WebClient", object()), _config("subtitlecat"))
    ref = {"a": "b"}
    assert source.validate_ref(ref) == {"a": "b"}
    assert source.validate_ref(ref) is ref


@pytest.mark.parametrize(
    ("source_cls", "kind", "ref"),
    [
        (AVSubtitlesSource, "avsubtitles", {"movie": "/movie123/ssis-123", "lang": "zh", "subid": "9001"}),
        (SubtitleCatSource, "subtitlecat", {"folder": "f1", "name": "a", "lang": "orig"}),
    ],
)
def test_validate_ref_accepts_valid(
    source_cls: type[SubtitleSource], kind: Literal["avsubtitles", "subtitlecat"], ref: dict[str, str]
) -> None:
    source = source_cls(cast("WebClient", object()), _config(kind))
    assert source.validate_ref(ref) == ref
    assert source.validate_ref(ref) is ref


@pytest.mark.parametrize(
    ("source_cls", "kind", "bad_ref"),
    [
        (
            AVSubtitlesSource,
            "avsubtitles",
            {"movie": "https://evil.example/a", "lang": "zh", "subid": "1"},
        ),
        (AVSubtitlesSource, "avsubtitles", {"movie": "/movie1/../x", "lang": "zh", "subid": "1"}),
        (SubtitleCatSource, "subtitlecat", {"folder": "..", "name": "a", "lang": "orig"}),
        (SubtitleCatSource, "subtitlecat", {"folder": "f1", "name": "a", "lang": "zh_CN"}),
    ],
)
def test_validate_ref_rejects_invalid(
    source_cls: type[SubtitleSource],
    kind: Literal["avsubtitles", "subtitlecat"],
    bad_ref: dict[str, str],
) -> None:
    source: SubtitleSource = source_cls(cast("WebClient", object()), _config(kind))
    with pytest.raises(SubtitleSourceError):
        source.validate_ref(bad_ref)
