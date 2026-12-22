"""字幕下载载荷校验: 编码探测、zip 安全解包、SRT 结构校验与番号精确匹配.

校验产物是 ``SubtitleFile`` (成员名 + 解码后的 UTF-8 正文); ``validate_srt_text``
模块级公开, 供译文重拼后的最终校验复用.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib

from .models import SubtitleFile

MAX_SUBTITLE_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_SUBTITLE_ZIP_ENTRIES = 16
MAX_SUBTITLE_UNCOMPRESSED_BYTES = 10 * 1024 * 1024

# 编码按命中率排序; gb18030/big5/shift_jis/euc_jp 字节空间重叠, 谁先匹配谁解释.
_DECODE_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "big5", "shift_jis", "euc_jp")

_SRT_TIMECODE_LINE = re.compile(r"^\d{2}:\d{2}:\d{2}[,.]\d{3} --> ", re.MULTILINE)
_HTML_PREFIXES = ("<html", "<!doctype")

# 番号 token: 母串 (可省, 如 FC2-778300) 或 数字-数字; 6 位-3 位是常见的无母串 CDID 形态.
_NUMBER_TOKEN = re.compile(r"(?i)(?<![A-Za-z0-9])(?:FC2-)?[A-Za-z0-9]+-\d+(?:-\d+)*|\b\d{6}-\d{3}\b")
_NUMBER_STRIP = re.compile(r"[^a-z0-9]+")

_ZIP_READ_CHUNK = 64 * 1024


class SubtitleValidationError(ValueError):
    """字幕载荷或译文未通过校验."""


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def decode_subtitle(raw: bytes) -> str:
    """按常见字幕编码顺序解码, 归一换行为 LF; 全部失败抛 ``SubtitleValidationError``."""
    for encoding in _DECODE_ENCODINGS:
        try:
            return _normalize_newlines(raw.decode(encoding))
        except UnicodeDecodeError:
            continue
    detail = ", ".join(_DECODE_ENCODINGS)
    raise SubtitleValidationError(f"字幕编码无法识别, 已尝试: {detail}")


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
    """
    wanted = normalize_number(target)
    if not wanted:
        return False
    return any(normalize_number(match.group(0)) == wanted for match in _NUMBER_TOKEN.finditer(text))
