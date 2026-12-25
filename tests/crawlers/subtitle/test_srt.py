"""SRT 解析/渲染/分块与译文重拼."""

import pytest

from amane.crawlers.subtitle.srt import (
    SrtCue,
    apply_translated_chunk,
    chunk_srt,
    parse_srt,
    render_srt,
)
from amane.crawlers.subtitle.validator import SubtitleValidationError

TWO_CUE_SRT = "1\n00:00:01,000 --> 00:00:02,000\n你好\n世界\n\n2\n00:00:03,000 --> 00:00:04,500\n第二行字幕\n"


def _two_cues() -> list[SrtCue]:
    return [
        SrtCue(index="1", timecode="00:00:01,000 --> 00:00:02,000", text="你好\n世界"),
        SrtCue(index="2", timecode="00:00:03,000 --> 00:00:04,500", text="第二行字幕"),
    ]


def test_parse_render_roundtrip() -> None:
    cues = parse_srt(TWO_CUE_SRT)
    assert cues == _two_cues()
    assert render_srt(cues) == TWO_CUE_SRT
    assert parse_srt(render_srt(_two_cues())) == _two_cues()
    assert parse_srt(TWO_CUE_SRT.replace("\n", "\r\n")) == _two_cues()


def test_parse_empty_text_returns_no_cues() -> None:
    assert parse_srt("") == []
    assert render_srt([]) == ""


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("1\n00:00:01,000 --> 00:00:02,000", "缺正文"),
        ("00:00:01,000 --> 00:00:02,000\n正文\n更多", "缺序号"),
        ("1\n没有时间码行\n正文", "缺时间码"),
        ("x\n00:00:01,000 --> 00:00:02,000\n正文", "序号非纯数字"),
        (
            "1\n00:00:01,000 --> 00:00:02,000\n正文\n\nx\n00:00:03,000 --> 00:00:04,000\n正文二",
            "第二块序号非纯数字",
        ),
    ],
)
def test_parse_rejects_bad_structure(text: str, reason: str) -> None:
    with pytest.raises(SubtitleValidationError):
        parse_srt(text)


def _numbered_cues(count: int) -> list[SrtCue]:
    return [
        SrtCue(
            index=str(i),
            timecode=f"00:00:0{i},000 --> 00:00:0{i},500",
            text="x" * (i + 1),
        )
        for i in range(count)
    ]


def test_chunk_limits_by_cues() -> None:
    chunks = chunk_srt(_numbered_cues(5), max_cues=2, max_chars=100)
    assert [[cue.index for cue in chunk] for chunk in chunks] == [
        ["0", "1"],
        ["2", "3"],
        ["4"],
    ]


def test_chunk_limits_by_chars() -> None:
    chunks = chunk_srt(_numbered_cues(5), max_cues=10, max_chars=8)
    assert [[cue.index for cue in chunk] for chunk in chunks] == [
        ["0", "1", "2"],
        ["3"],
        ["4"],
    ]


def test_chunk_rejects_single_oversized_cue() -> None:
    small = SrtCue(index="1", timecode="00:00:01,000 --> 00:00:02,000", text="x" * 5)
    big = SrtCue(index="2", timecode="00:00:03,000 --> 00:00:04,000", text="y" * 21)
    with pytest.raises(SubtitleValidationError):
        chunk_srt([small, big], max_cues=5, max_chars=20)


def test_chunk_default_limits() -> None:
    cues = [SrtCue(index=str(i), timecode="00:00:01,000 --> 00:00:02,000", text="x") for i in range(201)]
    chunks = chunk_srt(cues)
    assert [len(chunk) for chunk in chunks] == [200, 1]


def test_chunk_empty_cues() -> None:
    assert chunk_srt([]) == []


def test_apply_translated_chunk_preserves_original_timecode() -> None:
    original = _two_cues()
    translated_text = (
        "1\n00:00:09,999 --> 00:00:08,888\nhello\nworld\n\n2\n00:00:07,777 --> 00:00:06,666\nsecond line\n"
    )
    result = apply_translated_chunk(original, translated_text)
    assert result == [
        SrtCue(index="1", timecode="00:00:01,000 --> 00:00:02,000", text="hello\nworld"),
        SrtCue(index="2", timecode="00:00:03,000 --> 00:00:04,500", text="second line"),
    ]
    assert original == _two_cues()


@pytest.mark.parametrize(
    ("translated_text", "reason"),
    [
        ("", "空译文无 cue"),
        ("not srt", "非 SRT 结构"),
        ("1\n00:00:01,000 --> 00:00:02,000\nhello\n", "少一条"),
        (
            "1\n00:00:01,000 --> 00:00:02,000\nhello\n\n3\n00:00:03,000 --> 00:00:04,000\nworld\n",
            "序号不匹配",
        ),
    ],
)
def test_apply_translated_chunk_rejects(translated_text: str, reason: str) -> None:
    with pytest.raises(SubtitleValidationError):
        apply_translated_chunk(_two_cues(), translated_text)
