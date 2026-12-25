"""字幕下载载荷校验: 编码探测、zip 安全解包、SRT 结构校验与番号精确匹配.

校验产物是 ``SubtitleFile`` (成员名 + 解码后的 UTF-8 正文); ``validate_srt_text``
模块级公开, 供译文重拼后的最终校验复用.
"""

from __future__ import annotations

import io
import json
import math
import re
import zipfile
import zlib
from collections import Counter
from functools import lru_cache
from importlib.resources import files

from ..parsing import is_same_number
from .models import SubtitleFile

MAX_SUBTITLE_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_SUBTITLE_ZIP_ENTRIES = 16
MAX_SUBTITLE_UNCOMPRESSED_BYTES = 10 * 1024 * 1024

# gb18030/big5/shift_jis/euc_jp 字节空间重叠, 首个可解码者不等于正确解码. 列表视为候选集,
# 候选顺序仅在证据评分并列时作 tie-break (设计 §4.3).
_DECODE_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "big5", "shift_jis", "euc_jp")
_LEGACY_ENCODINGS = ("gb18030", "big5", "shift_jis", "euc_jp")
_KANA_ENCODINGS = frozenset({"gb18030", "shift_jis", "euc_jp"})
_HALFWIDTH_KANA_ENCODINGS = frozenset({"gb18030", "shift_jis"})

_SRT_TIMECODE_LINE = re.compile(r"^\d{2}:\d{2}:\d{2}[,.]\d{3} --> ", re.MULTILINE)
_HTML_PREFIXES = ("<html", "<!doctype")

# 番号 token: FC2 各种写法 (含裸 FC2PPV<id>), 母串+数字-数字, 或 6 位-3 位的无母串 CDID 形态.
_NUMBER_TOKEN = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:FC2(?:[-_]?PPV)?[-_]?\d+|(?:FC2-)?[A-Za-z0-9]+-\d+(?:-\d+)*)(?![A-Za-z0-9]|-\d)"
    r"|\b\d{6}-\d{3}\b"
)
_NUMBER_STRIP = re.compile(r"[^a-z0-9]+")

_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\u30fc\u30ff]")
_HALFWIDTH_KANA = re.compile(r"[\uff61-\uff9f]")
_CJK_PUNCTUATION = frozenset("、。，．！？：；「」『』【】（）《》〈〉…—―・−〜♪")

_ZIP_READ_CHUNK = 64 * 1024


class SubtitleValidationError(ValueError):
    """字幕载荷或译文未通过校验."""


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


@lru_cache(maxsize=1)
def _cjk_frequency() -> Counter[str]:
    """中文词表字符频率, 作为解码证据的常见度分: 乱码解码出的生僻字频率显著偏低."""
    data = json.loads(files("amane.utils").joinpath("zhcdict.json").read_bytes())
    frequency: Counter[str] = Counter()
    for value in data.values():
        if isinstance(value, dict):
            for key, target in value.items():
                frequency.update(key)
                frequency.update(target)
        elif isinstance(value, str):
            frequency.update(value)
    return frequency


@lru_cache(maxsize=1)
def _common_cjk() -> frozenset[str]:
    """GB2312 一级 / Big5 一级 / JIS 一级常用字集合; 乱码解码落到二级或未分配区时扣分."""
    chars: set[str] = set()
    for high in range(0xB0, 0xD8):
        for low in range(0xA1, 0xFF):
            if high == 0xD7 and low > 0xF9:
                continue
            try:
                chars.add(bytes([high, low]).decode("gb2312"))
            except UnicodeDecodeError:
                continue
    for high in range(0xA4, 0xC7):
        for low in range(0x40, 0xFE):
            if 0x7E < low < 0xA1 or (high == 0xC6 and low > 0x7E):
                continue
            try:
                chars.add(bytes([high, low]).decode("big5"))
            except UnicodeDecodeError:
                continue
    for row in range(0xB0, 0xD0):
        for cell in range(0xA1, 0xFF):
            try:
                char = bytes([row, cell]).decode("euc_jp")
            except UnicodeDecodeError:
                continue
            if len(char) == 1 and "\u4e00" <= char <= "\u9fff":
                chars.add(char)
    return frozenset(chars)


def _decode_evidence(text: str, encoding: str) -> tuple[float, int]:
    """解码结果的字符证据分与非 ASCII 字符数; 越高越可信.

    乱码的特征: 私用区/替换/控制字符、落到二级或未分配 CJK 区、生僻字与非对应语系字母.
    假名只在日文编码下是强证据; 常见汉字按词表频率加分; 非 ASCII 标点/符号同样是有意义内容.
    """
    frequency = _cjk_frequency()
    common = _common_cjk()
    score = 0.0
    non_ascii = 0
    for char, count in Counter(text).items():
        code = ord(char)
        if code < 0x80:
            if (code < 0x20 and char not in "\n\r\t") or code == 0x7F:
                score -= 20 * count
            continue
        non_ascii += count
        if 0xE000 <= code <= 0xF8FF or code == 0xFFFD:
            score -= 20 * count
        elif 0xFFF0 <= code <= 0xFFFF or 0x80 <= code <= 0x9F:
            score -= 10 * count
        elif _KANA.match(char):
            score += (3.0 if encoding in _KANA_ENCODINGS else -1.0) * count
        elif _HALFWIDTH_KANA.match(char):
            score += (0.5 if encoding in _HALFWIDTH_KANA_ENCODINGS else -1.5) * count
        elif char.isspace():
            score += 0.2 * count
        elif char in _CJK_PUNCTUATION:
            score += count
        elif char in common:
            score += 1.5 * count
            occurrences = frequency.get(char, 0)
            score += (min(math.log1p(occurrences) * 0.3, 2.0) - (0.3 if occurrences == 0 else 0.0)) * count
        elif char.isalpha():
            score -= 2.0 * count
        else:
            score += 0.2 * count
    return score, non_ascii


def _decode_candidates(raw: bytes) -> list[tuple[float, str, str, int]]:
    """旧式编码候选 → (证据分, 编码, 文本, 非 ASCII 数), 按证据与候选顺序排序."""
    candidates: list[tuple[float, str, str, int]] = []
    for encoding in _LEGACY_ENCODINGS:
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        score, non_ascii = _decode_evidence(text, encoding)
        candidates.append((score, encoding, text, non_ascii))
    candidates.sort(key=lambda item: (-item[0], _LEGACY_ENCODINGS.index(item[1])))
    return candidates


def decode_subtitle(raw: bytes) -> str:
    """按字符证据选出最可信的解码结果, 归一换行为 LF; 无法判定或证据不足抛 ``SubtitleValidationError``.

    严格可解码的 UTF-8 直接采用: 真实 Shift_JIS/Big5/EUC-JP/GB18030 文本几乎不可能碰巧是合法 UTF-8;
    BOM 仅接受合法 UTF-8. 旧式编码候选按字符证据评分取最优, 疑似乱码则拒绝.
    """
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return _normalize_newlines(raw.decode("utf-8-sig"))
        except UnicodeDecodeError as error:
            raise SubtitleValidationError("字幕编码无法识别: 带 BOM 但非合法 UTF-8") from error
    try:
        return _normalize_newlines(raw.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    candidates = _decode_candidates(raw)
    if not candidates:
        detail = ", ".join(_DECODE_ENCODINGS)
        raise SubtitleValidationError(f"字幕编码无法识别, 已尝试: {detail}")
    best_score, best_encoding, best_text, non_ascii = candidates[0]
    if non_ascii:
        if best_score <= 0 or best_score / non_ascii < 0.5:
            raise SubtitleValidationError(f"字幕编码无法识别: {best_encoding} 解码结果疑似乱码")
    elif best_score < 0:
        raise SubtitleValidationError("字幕编码无法识别: 含非法控制字符")
    return _normalize_newlines(best_text)


def validate_srt_text(text: str) -> str:
    """校验文本是可用的 SRT 字幕, 通过则返回 LF 归一并去除 BOM 的文本.

    非空 (去 BOM/空白后)、不以 ``<html``/``<!doctype`` 开头、至少一行 SRT 时间码.
    """
    normalized = _normalize_newlines(text).replace("\ufeff", "")
    stripped = normalized.strip()
    if not stripped:
        raise SubtitleValidationError("字幕内容为空")
    if stripped.lower().startswith(_HTML_PREFIXES):
        raise SubtitleValidationError("字幕内容是 HTML 页面而非字幕")
    if not _SRT_TIMECODE_LINE.search(stripped):
        raise SubtitleValidationError("字幕缺少 SRT 时间码行")
    return normalized


def validate_subtitle_bytes(payload: bytes, *, is_zip: bool, name: str = "") -> SubtitleFile:
    """校验下载载荷并产出 ``SubtitleFile``; zip 分支执行安全解包检查."""
    if not is_zip:
        return SubtitleFile(name=name, text=validate_srt_text(decode_subtitle(payload)))
    member_name, raw = _extract_zip_member(payload)
    return SubtitleFile(name=member_name, text=validate_srt_text(decode_subtitle(raw)))


def _extract_zip_member(payload: bytes) -> tuple[str, bytes]:
    """解出 zip 内唯一的 ``.srt`` 成员; 条目数/成员名/解压体积任一越界即拒绝."""
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_SUBTITLE_ZIP_ENTRIES:
                raise SubtitleValidationError(f"zip 条目数超过上限 {MAX_SUBTITLE_ZIP_ENTRIES}")
            _check_member_names(infos)
            srt_infos = [info for info in infos if not info.is_dir() and info.filename.lower().endswith(".srt")]
            if len(srt_infos) != 1:
                raise SubtitleValidationError(f"zip 应恰含 1 个 .srt 成员, 实际 {len(srt_infos)} 个")
            declared_total = sum(info.file_size for info in infos)
            if declared_total > MAX_SUBTITLE_UNCOMPRESSED_BYTES:
                raise SubtitleValidationError(
                    f"zip 声明的解压总量 {declared_total} 超过上限 {MAX_SUBTITLE_UNCOMPRESSED_BYTES}"
                )
            member = srt_infos[0]
            return member.filename, _read_bounded(archive, member)
    except zipfile.BadZipFile as error:
        raise SubtitleValidationError("zip 载荷无法解压") from error
    except zlib.error as error:
        raise SubtitleValidationError("zip 成员解压失败") from error


def _check_member_names(infos: list[zipfile.ZipInfo]) -> None:
    for info in infos:
        name = info.filename
        if not name:
            raise SubtitleValidationError("zip 存在空成员名")
        if "\\" in name:
            raise SubtitleValidationError(f"zip 成员名含反斜杠路径逃逸: {name!r}")
        if name.startswith("/"):
            raise SubtitleValidationError(f"zip 成员名是绝对路径: {name!r}")
        if ".." in name.split("/"):
            raise SubtitleValidationError(f"zip 成员名含 .. 段: {name!r}")


def _read_bounded(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> bytes:
    """限长读取成员, 防声明值造假 (声明的 file_size 与实际解压不一致) 的 zip 炸弹."""
    cap = MAX_SUBTITLE_UNCOMPRESSED_BYTES
    chunks: list[bytes] = []
    total = 0
    with archive.open(member) as stream:
        while chunk := stream.read(_ZIP_READ_CHUNK):
            total += len(chunk)
            if total > cap:
                raise SubtitleValidationError(f"zip 成员解压后超过大小上限 {cap}")
            chunks.append(chunk)
    return b"".join(chunks)


def normalize_number(s: str) -> str:
    """番号归一: casefold 后只保留字母与数字 (去除连字符/空白/括号等分隔符)."""
    return _NUMBER_STRIP.sub("", s.casefold())


def number_matches(text: str, target: str) -> bool:
    """文本中是否存在与 ``target`` 归一后一致的番号 token.

    token 按正则抽取且整体匹配 (``SSIS-328-123`` 是完整 token, 不匹配 ``SSIS-123``).
    FC2 番号走 ``is_same_number``: ``FC2-PPV-<id>`` 与 ``FC2-<id>`` 视为同一部.
    """
    wanted = normalize_number(target)
    if not wanted:
        return False
    return any(
        normalize_number(match.group(0)) == wanted or is_same_number(match.group(0), target)
        for match in _NUMBER_TOKEN.finditer(text)
    )
