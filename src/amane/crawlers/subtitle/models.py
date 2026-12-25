"""字幕域模型: 字幕语言/来源分类、候选与下载文件、中文排序偏好与异常."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from ...enums import Language


class SubtitleLanguage(StrEnum):
    """归一后的字幕语言; 原始语言码保留在候选的 ``raw_language``."""

    ZH = "zh"
    ZH_CN = "zh_cn"
    ZH_TW = "zh_tw"
    JA = "ja"
    EN = "en"
    OTHER = "other"


class SubtitleOrigin(StrEnum):
    """候选字幕的来源类别: 原生中文 / 外语原轴 / 站点机翻."""

    NATIVE_CHINESE = "native_chinese"
    NATIVE_FOREIGN = "native_foreign"
    MACHINE = "machine"


class SubtitleCandidate(BaseModel):
    """某字幕源搜索结果中的候选; ``ref`` 仅由同一来源解释, 不接受任意 URL."""

    source_id: str
    language: SubtitleLanguage
    raw_language: str = ""
    origin: SubtitleOrigin
    fmt: Literal["srt"] = "srt"
    title: str = ""
    score: float | None = None
    ref: dict[str, str]


class SubtitleFile(BaseModel):
    """下载校验后得到的字幕文件: 原始文件名与已解码的 UTF-8 正文."""

    name: str
    text: str


class SubtitleSourceError(Exception):
    """字幕源请求或下载失败的基类."""


class SubtitleQuotaExceededError(SubtitleSourceError):
    """字幕源配额/限额触发 (例如匿名每日下载额度已用完)."""


def normalize_subtitle_language(raw: str) -> SubtitleLanguage:
    """把来源语言码归一为 ``SubtitleLanguage``; 未知或空码归 ``OTHER``."""
    match raw.strip().lower():
        case "zh":
            return SubtitleLanguage.ZH
        case "zh-cn" | "zh_cn":
            return SubtitleLanguage.ZH_CN
        case "zh-tw" | "zh_tw":
            return SubtitleLanguage.ZH_TW
        case "ja" | "jp":
            return SubtitleLanguage.JA
        case "en":
            return SubtitleLanguage.EN
        case _:
            return SubtitleLanguage.OTHER


def chinese_language_rank(
    language: SubtitleLanguage,
    preference: Literal[Language.ZH_CN, Language.ZH_TW],
) -> int | None:
    """原生中文候选的偏好排序: 0 最优先, 1 为未分简繁, 2 为次选; 非中文返回 None.

    偏好 ``ZH_CN`` 时 ``ZH_CN`` > ``ZH`` > ``ZH_TW``; 偏好 ``ZH_TW`` 时对称.
    """
    if language == SubtitleLanguage.ZH:
        return 1
    if language == SubtitleLanguage.ZH_CN:
        return 0 if preference == Language.ZH_CN else 2
    if language == SubtitleLanguage.ZH_TW:
        return 0 if preference == Language.ZH_TW else 2
    return None
