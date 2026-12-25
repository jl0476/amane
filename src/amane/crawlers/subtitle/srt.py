"""SRT 解析/渲染/分块与译文重拼.

翻译管线按 cue 粒度拆分: 解析 → 分块 → 逐块送译 → 用 ``apply_translated_chunk``
以原 cue 的序号/时间码重拼译文正文, 保证时间轴永不被模型改写.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .validator import SubtitleValidationError

SUBTITLE_TRANSLATE_CHUNK_CUES = 200
SUBTITLE_TRANSLATE_CHUNK_CHARS = 200_000

_CUE_INDEX = re.compile(r"[0-9]+")
_CUE_SEPARATOR = re.compile(r"\n\s*\n")
_TIMECODE_MARK = "-->"


@dataclass
class SrtCue:
    """单条字幕: SRT 序号 (保留原文形式)、时间码行与正文 (可多行)."""

    index: str
    timecode: str
    text: str


def parse_srt(text: str) -> list[SrtCue]:
    """按空行分块解析 SRT; 序号非纯数字、时间码行缺 ``-->``、缺正文均抛错."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    cues: list[SrtCue] = []
    for block in _CUE_SEPARATOR.split(normalized):
        if not block.strip():
            continue
        # 末尾换行是文件终止符而非正文, 最后一块会带着它, 须剥掉.
        lines = block.rstrip("\n").split("\n")
        if len(lines) < 3:
            raise SubtitleValidationError(f"SRT 块需序号/时间码/正文三行以上: {block!r}")
        index = lines[0].strip()
        timecode = lines[1].strip()
        if not _CUE_INDEX.fullmatch(index):
            raise SubtitleValidationError(f"SRT 序号不是纯数字: {index!r}")
        if _TIMECODE_MARK not in timecode:
            raise SubtitleValidationError(f"SRT 时间码行缺少 {_TIMECODE_MARK}: {timecode!r}")
        cues.append(SrtCue(index=index, timecode=timecode, text="\n".join(lines[2:])))
    return cues


def render_srt(cues: Sequence[SrtCue]) -> str:
    """渲染为 SRT 文本: 块间空行分隔, 末尾换行; 无 cue 时为空串."""
    if not cues:
        return ""
    blocks = [f"{cue.index}\n{cue.timecode}\n{cue.text}" for cue in cues]
    return "\n\n".join(blocks) + "\n"


def chunk_srt(
    cues: Sequence[SrtCue],
    *,
    max_cues: int = SUBTITLE_TRANSLATE_CHUNK_CUES,
    max_chars: int = SUBTITLE_TRANSLATE_CHUNK_CHARS,
) -> list[list[SrtCue]]:
    """按 cue 数与正文总字符数上限顺序分块; 单 cue 正文超 ``max_chars`` 抛错."""
    chunks: list[list[SrtCue]] = []
    current: list[SrtCue] = []
    current_chars = 0
    for cue in cues:
        cue_chars = len(cue.text)
        if cue_chars > max_chars:
            raise SubtitleValidationError(f"单条字幕正文 {cue_chars} 字符超过分块上限 {max_chars}")
        if current and (len(current) >= max_cues or current_chars + cue_chars > max_chars):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(cue)
        current_chars += cue_chars
    if current:
        chunks.append(current)
    return chunks


def apply_translated_chunk(original: Sequence[SrtCue], translated_text: str) -> list[SrtCue]:
    """用译文重拼一个分块: cue 数与序号序列须与原块一致, 否则抛错.

    返回的新 cue 保留原 index/timecode, 只取译文 text.
    """
    translated = parse_srt(translated_text)
    if len(translated) != len(original):
        raise SubtitleValidationError(f"译文 cue 数不符: 原 {len(original)}, 译 {len(translated)}")
    for orig, trans in zip(original, translated, strict=True):
        if trans.index != orig.index:
            raise SubtitleValidationError(f"译文序号不匹配: 原 {orig.index!r}, 译 {trans.index!r}")
    return [
        SrtCue(index=orig.index, timecode=orig.timecode, text=trans.text)
        for orig, trans in zip(original, translated, strict=True)
    ]
