from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, field_validator, model_validator

from ..enums import ActorGender, Language, MetadataField
from ..utils.dates import normalize_calendar_date

if TYPE_CHECKING:
    from ..aggregate import AggregatedMetadata
    from ..enums import Language
    from ..parsing.file_info import ContentType


@dataclass
class SearchQuery:
    number: str
    file_path: str | None = None
    file_hash: str | None = None
    content_type: ContentType | None = None
    # 前序聚合结果 (已定值单源标量 + 第一段已抓到的图片地址), 只读; 仅 ``SourceTrait.NEEDS_PARTIAL`` 来源非空.
    # 为 ``None`` 当且仅当本次来源不在第二段; 单源路由下是空对象而非 ``None``.
    partial_result: AggregatedMetadata | None = None


@dataclass
class FetchOptions:
    language: Language | None = None


class ResponseModel(BaseModel):
    """外部 API 响应模型的基类: null 与字段缺失等价, 校验前丢弃 null, 落到字段默认值.

    默认值必须表达缺省: 集合用空集合, 可选对象与可空标量用 ``None``;
    数值字段的 ``0`` 若本身是合法取值 (如评分), 默认值必须改用 ``None``.
    """

    @model_validator(mode="before")
    @classmethod
    def _drop_null(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        return {key: item for key, item in value.items() if item is not None}


class FilmActor(BaseModel):
    """影片出演者. ``gender`` 缺省 ``unknown``; 名单语义能判定时爬虫必须写出 ``female`` / ``male``."""

    name: str
    gender: ActorGender = ActorGender.UNKNOWN


def film_actors(names: Iterable[str], *, gender: ActorGender = ActorGender.FEMALE) -> list[FilmActor]:
    """按同一性别构造出演者列表; 空名丢弃. 缺省女优, 与多数 JAV 出演栏语义一致."""
    return [FilmActor(name=name, gender=gender) for name in names if name]


def japanese_originals(title: str | None, plot: str | None) -> tuple[str | None, str | None, dict[str, str] | None]:
    """日文源原文字段的三元组 (original_title, original_plot, field_languages).

    原文采用传入值的净形 (去首尾空白, 空白视为缺省); 仅对给出的字段声明 ``jp``,
    未给出的字段不声明, 聚合层让后续来源补位 (宁缺勿猜).
    """
    original_title = (title or "").strip() or None
    original_plot = (plot or "").strip() or None
    languages: dict[str, str] = {}
    if original_title:
        languages[MetadataField.ORIGINAL_TITLE] = Language.JP
    if original_plot:
        languages[MetadataField.ORIGINAL_PLOT] = Language.JP
    return original_title, original_plot, languages or None


#: 来源未声明 ``score_max`` 时按十分制处理.
DEFAULT_SCORE_MAX = 10.0


def normalize_score(score: float, score_max: float | None) -> float:
    """按来源满分把评分换成十分制. 满分缺失或非正数时原样返回."""
    if score_max is None or score_max <= 0:
        return score
    return score * DEFAULT_SCORE_MAX / score_max


class MediaMetadata(BaseModel):
    number: str
    title: str | None = None
    # 源站原文双轨 (通常日文): 独立字段参与聚合, 翻译只改写 title / plot.
    original_title: str | None = None
    actors: list[FilmActor] = Field(default_factory=list)
    studio: str | None = None
    publisher: str | None = None
    release: str | None = None
    # 分钟. 外部 API 多以秒计时, 爬虫负责换算.
    runtime: int | None = None
    tags: list[str] = Field(default_factory=list)
    series: str | None = None
    plot: str | None = None
    original_plot: str | None = None
    poster_urls: list[str] = Field(default_factory=list)
    thumb_urls: list[str] = Field(default_factory=list)
    trailer_urls: list[str] = Field(default_factory=list)
    score: float | None = None
    # 评分满分: 来源量表不同 (5 / 10), 聚合据此归一为十分制. 缺省按 10 计.
    score_max: float | None = None
    external_id: str | None = None
    source_url: str | None = None
    # 逐字段语言声明: 键为字段名, 值为该字段取值语言; None 表示本源不声明, 未声明的字段不参与原文聚合.
    field_languages: dict[str, str] | None = None
    directors: list[str] = Field(default_factory=list)
    extrafanart: list[str] = Field(default_factory=list)
    # 幕后图地址 (片场 / 花絮): 聚合按来源分组 (AggregatedMetadata.behind_scenes), 不并入 extrafanart.
    behind_scenes: list[str] = Field(default_factory=list)

    @field_validator("actors", mode="before")
    @classmethod
    def _coerce_actors(cls, value: object) -> object:
        # 旧 raw / 插件 / 单测的 list[str] 收成 FilmActor, 性别 unknown.
        if not isinstance(value, list):
            return value
        out: list[object] = []
        for item in value:
            if isinstance(item, str):
                out.append({"name": item})
            else:
                out.append(item)
        return out

    @field_validator("release", mode="before")
    @classmethod
    def _normalize_release(cls, value: object) -> str | None:
        # 存库为 YYYY-MM-DD; ISO 日期时间只取日; 无法解析视为缺省.
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            msg = "release must be a string"
            raise TypeError(msg)
        return normalize_calendar_date(value)
