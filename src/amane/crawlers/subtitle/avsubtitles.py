"""AVSubtitles 内置字幕源: 搜索页 → 影片详情页 → 字幕详情页 → 下载页 → 下载端点.

所有出站经由基类 ``_get_text`` / ``_download`` (统一限流且单次尝试); 下载地址只由
``BASE_URL`` 与校验过的 ref 片段构造, ref 中的任意 URL 与路径逃逸片段一律拒绝.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

from parsel import Selector

from .base import SubtitleSource
from .models import (
    SubtitleCandidate,
    SubtitleFile,
    SubtitleLanguage,
    SubtitleOrigin,
    SubtitleQuotaExceededError,
    SubtitleSourceError,
    normalize_subtitle_language,
)
from .validator import (
    MAX_SUBTITLE_DOWNLOAD_BYTES,
    SubtitleValidationError,
    number_matches,
    validate_subtitle_bytes,
)

_QUOTA_MARKER = "due to abuse, a download limit"
_QUOTA_MESSAGE = "今日匿名下载额度已用完/受限；在设置填写并保存 AVSubtitles Cookie 后立即生效，或稍后再试"

_FC2_PPV_PREFIX = re.compile(r"(?i)^FC2-PPV-")
_MOVIE_LINK = re.compile(r"/movie\d+/[^/]+")
_SUBTITLE_LINK = re.compile(r"^/movie\d+/[^/]+/subtitles/([^/]+)/([^/]+)$")
_REF_PATTERNS: dict[str, re.Pattern[str]] = {
    "movie": re.compile(r"^/movie\d+/[^/]+$"),
    "lang": re.compile(r"^[a-z0-9_-]+$"),
    "subid": re.compile(r"^\d+$"),
}
_NON_SRT_FORMATS = ("ass", "ssa", "vtt")
_CHINESE_LANGUAGES = frozenset({SubtitleLanguage.ZH, SubtitleLanguage.ZH_CN, SubtitleLanguage.ZH_TW})


def _cookie_dict(cookie: str | None) -> dict[str, str]:
    """把 ``a=1; b=2`` 形态的配置解析为 cookie 字典; 忽略空段与无 ``=`` 段."""
    parsed: dict[str, str] = {}
    if not cookie:
        return parsed
    for segment in cookie.split(";"):
        name, sep, value = segment.partition("=")
        name = name.strip()
        if not sep or not name:
            continue
        parsed[name] = value.strip()
    return parsed


def _search_query(number: str) -> str:
    """检索词形态: 站点检索不识别 ``FC2-PPV-`` 前缀, 归一为 ``FC2-``; 其余原样."""
    return _FC2_PPV_PREFIX.sub("FC2-", number)


class AVSubtitlesSource(SubtitleSource):
    """AVSubtitles (avsubtitles.com) 字幕源."""

    BASE_URL = "https://www.avsubtitles.com"

    def _cookies(self) -> dict[str, str]:
        return _cookie_dict(self.config.cookie)

    def _check_quota(self, text: str) -> None:
        """命中站点限额页文案即抛配额异常; 判定大小写不敏感."""
        if _QUOTA_MARKER in text.lower():
            raise SubtitleQuotaExceededError(_QUOTA_MESSAGE)

    async def search(self, number: str) -> list[SubtitleCandidate]:
        query = _search_query(number)
        listing = await self._get_text(f"{self.BASE_URL}/search_results.php?search={quote(query)}")
        movie_paths: list[str] = []
        for card in Selector(text=listing).css(".card"):
            movie_path = self._card_movie_path(card)
            if movie_path is None or movie_path in movie_paths:
                continue
            card_text = " ".join(card.css("::text").getall())
            if not number_matches(f"{card_text} {movie_path}", number):
                continue
            movie_paths.append(movie_path)
        candidates: list[SubtitleCandidate] = []
        for movie_path in movie_paths:
            detail = await self._get_text(f"{self.BASE_URL}{movie_path}")
            candidates.extend(self._subtitle_candidates(movie_path, detail))
        return candidates

    @staticmethod
    def _card_movie_path(card: Selector) -> str | None:
        for href in card.css("a::attr(href)").getall():
            found = _MOVIE_LINK.search(href)
            if found is not None:
                return found.group(0)
        return None

    def _subtitle_candidates(self, movie_path: str, detail: str) -> list[SubtitleCandidate]:
        candidates: list[SubtitleCandidate] = []
        for row in Selector(text=detail).css('a[href*="/subtitles/"]'):
            found = _SUBTITLE_LINK.match(row.attrib.get("href") or "")
            if found is None:
                continue
            lang, subid = found.group(1), found.group(2)
            row_text = " ".join(row.css("::text").getall())
            if any(marker in row_text.lower() for marker in _NON_SRT_FORMATS):
                continue
            language = normalize_subtitle_language(lang)
            candidates.append(
                SubtitleCandidate(
                    source_id=self.source_id,
                    language=language,
                    raw_language=lang,
                    origin=(
                        SubtitleOrigin.NATIVE_CHINESE
                        if language in _CHINESE_LANGUAGES
                        else SubtitleOrigin.NATIVE_FOREIGN
                    ),
                    fmt="srt",
                    title=row_text.strip(),
                    score=None,
                    ref={"movie": movie_path, "lang": lang, "subid": subid},
                )
            )
        return candidates

    async def download(self, candidate: SubtitleCandidate) -> SubtitleFile:
        ref = self._validated_ref(candidate.ref)
        detail_url = f"{self.BASE_URL}{ref['movie']}/subtitles/{ref['lang']}/{ref['subid']}"
        detail_html = await self._get_text(detail_url)
        self._check_quota(detail_html)
        form = Selector(text=detail_html)
        subid = form.css('input[name="subid"]::attr(value)').get()
        revid = form.css('input[name="revid"]::attr(value)').get()
        if not subid or not revid:
            raise SubtitleSourceError(f"字幕详情页缺少 subid/revid 表单字段: {detail_url}")
        page_url = f"{self.BASE_URL}/download_page.php?subid={subid}&revid={revid}"
        page_text = await self._get_text(page_url, headers={"Referer": detail_url})
        self._check_quota(page_text)
        with tempfile.TemporaryDirectory(prefix="amane-subtitle-") as tmp_dir:
            dest = Path(tmp_dir) / "payload"
            ok = await self._download(
                f"{self.BASE_URL}/download_sub.php?subid={subid}&revid={revid}",
                dest,
                headers={"Referer": page_url},
                max_bytes=MAX_SUBTITLE_DOWNLOAD_BYTES,
            )
            if not ok:
                raise SubtitleValidationError("字幕下载失败或超过大小上限")
            payload = dest.read_bytes()
        self._check_quota(payload.decode("utf-8", errors="ignore"))
        return validate_subtitle_bytes(payload, is_zip=True)

    @staticmethod
    def _validated_ref(ref: dict[str, str]) -> dict[str, str]:
        """校验候选 ref 的键集合与值形态; 拒绝任意 URL 与路径逃逸片段."""
        if set(ref) != set(_REF_PATTERNS):
            raise SubtitleSourceError(f"ref 键集合不符合预期: {sorted(ref)}")
        for key, pattern in _REF_PATTERNS.items():
            if not pattern.fullmatch(ref[key]):
                raise SubtitleSourceError(f"ref[{key!r}] 值形态不合法: {ref[key]!r}")
        movie_segment = unquote(ref["movie"].rsplit("/", 1)[-1])
        if movie_segment in (".", "..") or "/" in movie_segment or "\\" in movie_segment:
            raise SubtitleSourceError(f"ref['movie'] 值形态不合法: {ref['movie']!r}")
        return ref
