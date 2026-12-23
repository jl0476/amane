"""SubtitleCat 内置字幕源: 搜索页 → 条目页 → 原轴/机翻候选.

所有出站经由基类 ``_get_text`` / ``_download`` (统一限流且单次尝试); 下载地址只由
``BASE_URL`` 与校验过的 ref 片段构造. 原轴语言由正文前 2000 字的字符证据判定,
站点机翻仅在 ``allow_machine_translated`` 开启时作为候选.
"""

from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

from parsel import Selector

from ...utils.language import has_han, has_kana, has_latin
from .base import SubtitleSource
from .models import (
    SubtitleCandidate,
    SubtitleFile,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleSourceError,
    normalize_subtitle_language,
)
from .validator import (
    MAX_SUBTITLE_DOWNLOAD_BYTES,
    SubtitleValidationError,
    number_matches,
    validate_subtitle_bytes,
)

_logger = logging.getLogger(__name__)

_ITEM_LINK = re.compile(r"^/subs/([^/]+)/([^/]+)\.html$")
_SRT_LINK = re.compile(r"^/subs/([^/]+)/([^/]+?)-(orig|[a-z]{2}(?:-[a-z]{2})?)\.srt$")
_REF_KEYS = frozenset({"folder", "name", "lang"})
_REF_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
_REF_LANG = re.compile(r"^(?:orig|[a-z]{2}(?:-[a-z]{2})?)$")
_ORIG_SAMPLE_CHARS = 2000


def _valid_segment(value: str) -> bool:
    """与 download 的 ref 校验同口径: 字符合法且不是 ``.`` / ``..`` 或隐藏段."""
    return bool(_REF_SEGMENT.fullmatch(value)) and not value.startswith(".")


def _orig_language(text: str) -> SubtitleLanguage:
    """取正文前 2000 字按字符证据判定语言; 三个判据都不命中归 ``OTHER``."""
    sample = text[:_ORIG_SAMPLE_CHARS]
    if has_kana(sample):
        return SubtitleLanguage.JA
    if has_han(sample):
        return SubtitleLanguage.ZH
    if has_latin(sample):
        return SubtitleLanguage.EN
    return SubtitleLanguage.OTHER


class SubtitleCatSource(SubtitleSource):
    """SubtitleCat (subtitlecat.com) 字幕源: 原轴 + 站点机翻兜底."""

    BASE_URL = "https://www.subtitlecat.com"

    async def search(self, number: str) -> list[SubtitleCandidate]:
        listing = await self._get_text(f"{self.BASE_URL}/index.php?search={quote(number)}")
        entries: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for anchor in Selector(text=listing).css("a[href]"):
            found = _ITEM_LINK.match(unquote(anchor.attrib.get("href") or ""))
            if found is None:
                continue
            folder, file = found.group(1), found.group(2)
            if not _valid_segment(folder) or not _valid_segment(file):
                continue
            if (folder, file) in seen:
                continue
            title = " ".join(anchor.css("::text").getall()).strip()
            if not number_matches(f"{title} {found.group(0)}", number):
                continue
            seen.add((folder, file))
            entries.append((folder, file, title))
        candidates: list[SubtitleCandidate] = []
        for folder, file, title in entries:
            detail = await self._get_text(f"{self.BASE_URL}/subs/{quote(folder)}/{quote(file)}.html")
            candidates.extend(await self._entry_candidates(folder, title, detail))
        return candidates

    async def _entry_candidates(self, folder: str, title: str, detail: str) -> list[SubtitleCandidate]:
        links_by_name: dict[str, dict[str, str]] = {}
        for href in Selector(text=detail).css("a::attr(href)").getall():
            found = _SRT_LINK.match(unquote(href))
            if found is None:
                continue
            name, lang = found.group(2), found.group(3)
            links_by_name.setdefault(name, {}).setdefault(lang, href)
        candidates: list[SubtitleCandidate] = []
        for name, links in links_by_name.items():
            candidate = await self._orig_candidate(folder, name, title, links)
            if candidate is not None:
                candidates.append(candidate)
            candidates.extend(self._machine_candidates(folder, name, title, links))
        return candidates

    async def _orig_candidate(
        self,
        folder: str,
        name: str,
        title: str,
        links: dict[str, str],
    ) -> SubtitleCandidate | None:
        """抓取原轴并判定语言; 载荷未通过校验的条目跳过并告警."""
        if "orig" not in links:
            return None
        try:
            text = await self._fetch_bytes(f"{self.BASE_URL}{links['orig']}")
        except SubtitleValidationError as error:
            _logger.warning("跳过 SubtitleCat 原轴候选 %s: %s", name, error)
            return None
        language = _orig_language(text)
        return SubtitleCandidate(
            source_id=self.source_id,
            language=language,
            raw_language="orig",
            origin=(
                SubtitleOrigin.NATIVE_CHINESE if language is SubtitleLanguage.ZH else SubtitleOrigin.NATIVE_FOREIGN
            ),
            fmt="srt",
            title=title,
            score=None,
            ref={"folder": folder, "name": name, "lang": "orig"},
        )

    def _machine_candidates(
        self,
        folder: str,
        name: str,
        title: str,
        links: dict[str, str],
    ) -> list[SubtitleCandidate]:
        if not self.config.allow_machine_translated:
            return []
        return [
            SubtitleCandidate(
                source_id=self.source_id,
                language=normalize_subtitle_language(lang),
                raw_language=lang,
                origin=SubtitleOrigin.MACHINE,
                fmt="srt",
                title=title,
                score=None,
                ref={"folder": folder, "name": name, "lang": lang},
            )
            for lang in links
            if lang != "orig"
        ]

    async def _fetch_bytes(self, url: str) -> str:
        """经限流下载单文件 SRT 并解码; 失败/超限抛 ``SubtitleValidationError``, ``RequestError`` 向上传播."""
        with tempfile.TemporaryDirectory(prefix="amane-subtitle-") as tmp_dir:
            dest = Path(tmp_dir) / "payload"
            ok = await self._download(url, dest, max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)
            if not ok:
                raise SubtitleValidationError("字幕下载失败或超过大小上限")
            payload = dest.read_bytes()
        return validate_subtitle_bytes(payload, is_zip=False).text

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        ref = self._validated_ref(candidate.ref)
        folder, name, lang = ref["folder"], ref["name"], ref["lang"]
        url = f"{self.BASE_URL}/subs/{quote(folder)}/{quote(name)}-{lang}.srt"
        with tempfile.TemporaryDirectory(prefix="amane-subtitle-") as tmp_dir:
            dest = Path(tmp_dir) / "payload"
            ok = await self._download(url, dest, max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES)
            if not ok:
                raise SubtitleValidationError("字幕下载失败或超过大小上限")
            payload = dest.read_bytes()
        return validate_subtitle_bytes(payload, is_zip=False, name=f"{name}-{lang}.srt")

    @staticmethod
    def _validated_ref(ref: dict[str, str]) -> dict[str, str]:
        """校验候选 ref 三段; 拒绝任意 URL 与路径逃逸片段 (``/``、``..``、``.`` 开头)."""
        if set(ref) != _REF_KEYS:
            raise SubtitleSourceError(f"ref 键集合不符合预期: {sorted(ref)}")
        for key in ("folder", "name"):
            value = ref[key]
            if not _valid_segment(value):
                raise SubtitleSourceError(f"ref[{key!r}] 值形态不合法: {value!r}")
        if not _REF_LANG.fullmatch(ref["lang"]):
            raise SubtitleSourceError(f"ref[lang] 值形态不合法: {ref['lang']!r}")
        return ref
