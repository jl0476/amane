"""字幕载荷校验: 编码解码、SRT 结构、zip 安全边界与番号精确匹配."""

import io
import zipfile

import pytest

from amane.crawlers.subtitle.validator import (
    SubtitleValidationError,
    decode_subtitle,
    normalize_number,
    number_matches,
    validate_srt_text,
    validate_subtitle_bytes,
)

SRT_TEXT = "1\n00:00:01,000 --> 00:00:02,000\n字幕正文\n"
SRT_UTF8 = SRT_TEXT.encode("utf-8")
SRT_GB18030 = SRT_TEXT.encode("gb18030")
SRT_BIG5_TEXT = "1\n00:00:01,000 --> 00:00:02,000\n中文字幕測試，這是一段字幕。\n"
SRT_TRADITIONAL = SRT_BIG5_TEXT.encode("big5")
SRT_JA_TEXT = "1\n00:00:01,000 --> 00:00:02,000\nこんにちは、日本語字幕です。\n"
SRT_SHIFT_JIS = SRT_JA_TEXT.encode("shift_jis")
SRT_EUC_JP = SRT_JA_TEXT.encode("euc_jp")


def _zip_bytes(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("raw_bytes", "expected_text"),
    [
        (b"\xef\xbb\xbf" + SRT_UTF8, SRT_TEXT),
        (SRT_UTF8, SRT_TEXT),
        (SRT_GB18030, SRT_TEXT),
        (SRT_TRADITIONAL, SRT_BIG5_TEXT),
        (SRT_SHIFT_JIS, SRT_JA_TEXT),
        (SRT_EUC_JP, SRT_JA_TEXT),
    ],
)
def test_decode_encodings_full_text(raw_bytes: bytes, expected_text: str) -> None:
    # 字节空间重叠, 断言完整正文而非前缀, 避免乱码解码误报命中
    assert decode_subtitle(raw_bytes) == expected_text


def test_decode_utf8_exact_text() -> None:
    assert decode_subtitle(b"\xef\xbb\xbf" + SRT_UTF8) == SRT_TEXT
    assert decode_subtitle(SRT_UTF8) == SRT_TEXT


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("Très bien", id="法文重音"),
        pytest.param("Café", id="法文单重音"),
        pytest.param("Schön", id="德文变音"),
        pytest.param("¿Cómo estás?", id="西文倒问号"),
        pytest.param("He said, “We’re done.”", id="英文智能引号"),
        pytest.param("Wait — what happened?", id="英文破折号"),
        pytest.param("It’s over", id="英文撇号"),
        pytest.param("♪♪♪", id="音符符号"),
        pytest.param("　", id="全角空格"),
    ],
)
def test_decode_utf8_non_cjk_and_symbols(body: str) -> None:
    """合法 UTF-8 的拉丁变音/排版符号/全角标点须原样解出, 不被误判为 CJK 编码."""
    text = f"1\n00:00:01,000 --> 00:00:02,000\n{body}\n"
    assert decode_subtitle(text.encode("utf-8")) == text


def test_decode_short_big5_not_garbled() -> None:
    """双字节短 Big5 正文不得被假名编码解释成乱码."""
    assert decode_subtitle("中文".encode("big5")) == "中文"


@pytest.mark.parametrize(
    "raw_bytes",
    [
        pytest.param(b"\x81\x30\x81\x30" * 4, id="gb18030 解出非法生僻字"),
        pytest.param(b"\x81\x40\x81\x40" * 4, id="shift_jis 全角空格乱码"),
        pytest.param(bytes([0x81, 0x40]) * 8, id="重复空区字节"),
    ],
)
def test_decode_rejects_mojibake(raw_bytes: bytes) -> None:
    """所有候选编码解出乱码时拒绝写入, 不回退猜测."""
    with pytest.raises(SubtitleValidationError):
        decode_subtitle(raw_bytes)


def test_invalid_bytes_and_html_rejected() -> None:
    with pytest.raises(SubtitleValidationError):
        decode_subtitle(b"\xff\xff\x80\x80")
    with pytest.raises(SubtitleValidationError):
        validate_subtitle_bytes(b" \n<!DOCTYPE html><html><body>404</body></html>\n", is_zip=False)
    with pytest.raises(SubtitleValidationError):
        validate_subtitle_bytes(b"<html><body>404</body></html>", is_zip=False)


def test_empty_and_missing_timecode_rejected() -> None:
    with pytest.raises(SubtitleValidationError):
        validate_subtitle_bytes(b"", is_zip=False)
    with pytest.raises(SubtitleValidationError):
        validate_subtitle_bytes("1\n没有时间码的正文\n".encode(), is_zip=False)


def test_zip_valid_returns_single_srt() -> None:
    payload = _zip_bytes(
        ("readme.txt", b"info nfo"),
        ("Subs/", b""),
        ("Subs/Movie.ZH-CN.SRT", SRT_UTF8),
    )
    subtitle = validate_subtitle_bytes(payload, is_zip=True)
    assert subtitle.name == "Subs/Movie.ZH-CN.SRT"
    assert subtitle.text == SRT_TEXT


@pytest.mark.parametrize(
    ("members", "reason"),
    [
        ([(f"part{i}.srt", SRT_UTF8) for i in range(17)], "条目数超过上限"),
        ([("readme.txt", b"no subtitle here")], "不含 .srt 成员"),
        ([("a.srt", SRT_UTF8), ("b.srt", SRT_UTF8)], "多于一个 .srt 成员"),
        ([("../x.srt", SRT_UTF8)], "成员名含 .. 段"),
        ([("/abs.srt", SRT_UTF8)], "成员名是绝对路径"),
        ([("dir\\escape.srt", SRT_UTF8)], "成员名含反斜杠路径逃逸"),
    ],
)
def test_zip_rejects(members: list[tuple[str, bytes]], reason: str) -> None:
    with pytest.raises(SubtitleValidationError):
        validate_subtitle_bytes(_zip_bytes(*members), is_zip=True)


def test_zip_uncompressed_cap_monkeypatched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("amane.crawlers.subtitle.validator.MAX_SUBTITLE_UNCOMPRESSED_BYTES", 8)
    payload = _zip_bytes(("small.srt", SRT_UTF8))
    with pytest.raises(SubtitleValidationError):
        validate_subtitle_bytes(payload, is_zip=True)


def test_validate_srt_text_returns_lf_normalized() -> None:
    assert validate_srt_text("1\r\n00:00:01,000 --> 00:00:02,000\r\n你好\r\n") == (
        "1\n00:00:01,000 --> 00:00:02,000\n你好\n"
    )
    assert validate_srt_text("\ufeff" + SRT_TEXT) == SRT_TEXT


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "空串"),
        ("  \n\t ", "去空白后为空"),
        ("<html><body>404</body></html>", "HTML"),
        ("\ufeff  <html>404</html>", "BOM 与空白前缀的 HTML"),
        ("  <!DOCTYPE html><html>404</html>", "空白前缀的 DOCTYPE"),
        ("1\n没有时间码的正文", "无时间码行"),
    ],
)
def test_validate_srt_text_rejects(text: str, reason: str) -> None:
    with pytest.raises(SubtitleValidationError):
        validate_srt_text(text)


@pytest.mark.parametrize(
    ("text", "target", "expected"),
    [
        ("[SSIS-123] title", "SSIS-123", True),
        ("SSIS-328-123", "SSIS-123", False),
        ("SSIS-1230", "SSIS-123", False),
        ("ssis 123", "SSIS-123", False),
        ("[FC2-778300]", "FC2-778300", True),
        ("[FC2-778300]", "FC2-PPV-778300", True),
        ("[FC2-PPV-778300]", "FC2-778300", True),
        ("[FC2PPV778300]", "FC2-778300", True),
        ("[FC2_778300]", "FC2-778300", True),
        ("[FC2-7783001]", "FC2-778300", False),
        ("ssis-123", "SSIS-123", True),
        ("/subs/f1/SSIS-123.html", "SSIS-123", True),
        ("no number at all", "SSIS-123", False),
        ("", "SSIS-123", False),
        ("SSIS-123", "", False),
    ],
)
def test_number_matches_exact(text: str, target: str, expected: bool) -> None:
    assert number_matches(text, target) == expected


@pytest.mark.parametrize(
    ("s", "expected"),
    [
        ("SSIS-123", "ssis123"),
        ("FC2-778300", "fc2778300"),
        ("A1-B2 C3", "a1b2c3"),
        ("!!!", ""),
        ("", ""),
    ],
)
def test_normalize_number(s: str, expected: str) -> None:
    assert normalize_number(s) == expected
