"""Kodi ``<movie>`` NFO, 供 Emby / Jellyfin / Kodi 读取."""

import os
import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import aiofiles
import structlog
from pydantic import BaseModel, Field

from ..config import AdditionalTagsConfig
from ..parsing import FileInfo, Mosaic, split_number
from ..utils.text import strip_illegal_xml_chars
from .resource_store import RESOURCE_URL_PREFIX

if TYPE_CHECKING:
    from ..db.models import Metadata


logger = structlog.get_logger()


_XML_ESCAPE_MAP: dict[str, str] = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    "'": "&apos;",
    '"': "&quot;",
}


def _escape_xml(text: str) -> str:
    """写进 XML 文本节点: 先剥非法字符 (存量脏数据兜底), 再转义; 换行原样保留."""
    escaped = strip_illegal_xml_chars(text)
    for char, entity in _XML_ESCAPE_MAP.items():
        escaped = escaped.replace(char, entity)
    return escaped


def _title_with_number(number: str, title: str) -> str:
    """NFO 显示标题: 「番号 + 空格 + 标题」; 标题已以番号开头时不再重复拼接.

    番号后须为非字母数字, 否则 ``ABF-06`` 会把 ``ABF-062`` 当作自己的前缀.
    """
    text = title.strip()
    if number:
        match = re.match(re.escape(number), text, re.IGNORECASE)
        if match is not None:
            rest = text[match.end() :]
            if not rest or not rest[0].isalnum():
                text = rest.strip()
    return f"{number} {text}".strip()


# outline 摘要的分隔符: 句号 / 问号 / 叹号 / 换行, 多个分隔符以最早出现者为准.
_SUMMARY_SEPARATORS: tuple[str, ...] = ("。", "？", "！", "\n")


def _set_collection_name(metadata: Metadata, options: NfoOptions) -> str | None:
    """``<set><name>`` 的集合来源选择 (规格 3.4.3): 按 set_by_* 顺序取第一个非空来源.

    顺序 演员首位 → 番号前缀 → 系列; 全部未开启或来源为空时回退 ``metadata.series``
    (默认开关全 False 即现状: 集合名 = 系列, 输出不变). 没有任何可用来源时不写 ``<set>``.
    """
    if options.set_by_actress and metadata.actors:
        return metadata.actors[0]
    if options.set_by_serial_name and metadata.number:
        prefix = split_number(metadata.number)[0]
        if prefix:
            return prefix
    return metadata.series or None


_SUMMARY_MAX_BYTES = 120

# 元素名可用字符: cache_key 里的 ``:`` (多语言站) 与空格等字符会使元素名无法解析, 一律替换为 ``_``.
_SITE_ID_INVALID_CHARS = re.compile(r"[^A-Za-z0-9_.-]")


def _clip_utf8(text: str, limit: int) -> str:
    """按 UTF-8 字节截断到最长合法前缀, 不切开多字节字符."""
    data = text.encode("utf-8")[:limit]
    while data:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            data = data[:-1]
    return ""


def _plot_summary(plot: str) -> str:
    """outline 摘要: 第一个句号 / 问号 / 叹号 / 换行之前的内容; 无分隔符时按 UTF-8 字节截断."""
    cut = len(plot)
    for separator in _SUMMARY_SEPARATORS:
        index = plot.find(separator)
        if index != -1 and index < cut:
            cut = index
    if cut < len(plot):
        return plot[:cut]
    return _clip_utf8(plot, _SUMMARY_MAX_BYTES)


def _site_id_element(site: str) -> str:
    """external_ids 的键是 cache_key, 直接拼进元素名会写出 ``<r18dev:jpid>`` 这类非法 XML.

    键里的非名称字符替换为 ``_`` 作分段, 清洗过的键与 ``id`` 之间同样以 ``_`` 分隔
    (``r18dev:jp`` → ``r18dev_jp_id``); 无需清洗的键维持现状 (``javdb`` → ``javdbid``).
    """
    sanitized = _SITE_ID_INVALID_CHARS.sub("_", site)
    if sanitized == site:
        return f"{site}id"
    return f"{sanitized}_id"


def _compose_title(
    template: str | None,
    metadata: Metadata,
    *,
    title: str,
) -> str | None:
    """按模板组合标题; 模板为 None 返回 None (调用方回退「番号 空格 标题」).

    占位符 {actor} / {number} / {title} 以字段值代入, 来源缺失按空串; 多余空格折叠.
    {actor} 取首位演员. 组合结果全空时返回空串 (调用方按标题缺失处理, 元素不写).
    占位符以 str.replace 逐个代入, 不走 str.format —— 模板里的非法占位符是用户数据, 不是格式串.
    """
    if template is None:
        return None
    actor = metadata.actors[0] if metadata.actors else ""
    composed = template.replace("{actor}", actor).replace("{number}", metadata.number).replace("{title}", title)
    return " ".join(composed.split())


# 马赛克标记的展示文案 (docs/dev/terms.md: 无码 / 破解 / 流出); 有码是条目类型, 不在此列.
_MOSAIC_LABELS: dict[Mosaic, str] = {
    Mosaic.UNCENSORED: "无码",
    Mosaic.CRACKED: "破解",
    Mosaic.LEAKED: "流出",
}


def _additional_tags(metadata: Metadata, file_info: FileInfo | None, config: AdditionalTagsConfig) -> list[str]:
    """动态附加标签, 顺序: 番号前缀 / 演员 / 分辨率 / 马赛克 / 中字 / 系列 / 片商 / 发行商 / 字面.

    每类在开关打开且来源非空时才产出; 标量类的模板以字段名占位符替换 (不用 str.format,
    避免模板里的非法占位符变成格式串注入面).
    """
    tags: list[str] = []
    if config.serial_name:
        prefix = split_number(metadata.number)[0]
        if prefix:
            tags.append(prefix)
    if config.actors:
        tags.extend(actor for actor in metadata.actors if actor)
    if file_info is not None:
        if config.resolution and file_info.definition:
            tags.append(file_info.definition)
        if config.mosaic and file_info.mosaic is not None:
            tags.append(_MOSAIC_LABELS[file_info.mosaic])
        if config.has_subtitle and file_info.has_subtitle:
            tags.append(config.subtitle_format)
    for enabled, source, placeholder, template in (
        (config.series, metadata.series, "series", config.series_format),
        (config.studio, metadata.studio, "studio", config.studio_format),
        (config.publisher, metadata.publisher, "publisher", config.publisher_format),
    ):
        if enabled and source:
            tags.append(template.replace(f"{{{placeholder}}}", source))
    tags.extend(tag for tag in config.literal if tag)
    return tags


class NfoOptions(BaseModel):
    """write_nfo 的元素开关, 字段名即对应的 XML 元素名.

    默认值构成 NFO 的固定模板口径; votes / country / customrating 当前无数据来源, 开启也不输出元素;
    set_by_* / tagline_format / add_part_to_title / add_translated_by 尚未接线, 当前不影响输出.
    additional_tags 是动态附加标签 (逐类开关 + 模板, 见 :class:`AdditionalTagsConfig`):
    文件级来源 (分辨率 / 马赛克 / 中字) 只在调用方传入 ``file_info`` 时可算.
    """

    model_config = {"extra": "forbid"}

    # 标题类
    title: bool = True
    originaltitle: bool = True
    originaltitle_source: Literal["title", "original"] = "title"
    sorttitle: bool = True
    # 剧情类
    plot: bool = True
    outline: bool = True
    outline_summary: bool = False
    originalplot: bool = False
    # 人物类
    actor: bool = True
    director: bool = True
    # 日期类
    premiered: bool = True
    releasedate: bool = True
    year: bool = True
    # 其它
    num: bool = True
    runtime: bool = True
    votes: bool = False
    score: bool = True
    criticrating: bool = True
    country: bool = False
    mpaa: bool = True
    mpaa_value: str = "JP-18+"
    customrating: bool = False
    series: bool = True
    set: bool = True
    tag: bool = True
    genre: bool = True
    studio: bool = True
    maker: bool = True
    publisher: bool = True
    label: bool = True
    poster: bool = True
    cover: bool = True
    fanart: bool = True
    trailer: bool = True
    website: bool = False
    external_ids: bool = True
    add_part_to_title: bool = False
    add_translated_by: bool = False
    tagline_format: str | None = None
    title_format: str | None = None
    """标题模板 (占位符 {actor} / {number} / {title}); None = 「番号 空格 标题」. 详见 NfoConfig 同名字段."""
    set_by_actress: bool = False
    set_by_serial_name: bool = False
    set_by_series: bool = False
    additional_tags: AdditionalTagsConfig = Field(default_factory=AdditionalTagsConfig)


@dataclass(frozen=True)
class NfoImagePaths:
    """库内附属产物的实际路径; NFO 的图片元素写这些文件而非元数据里的地址.

    元数据里的图片地址是**内部引用** (``/api/resources/<hash>``) 或站点外链 —— 前者对本机 API
    有意义, 后者让媒体服务器每次重新下载; 两者都不是媒体服务器能消费的文件引用. 媒体服务器
    按 NFO 同目录 (或 NFO 里给的路径) 找附属文件, 因此写库内实际路径.

    ``<trailer>`` 不在其中: 预告片按外链写, 不取库内副本.
    """

    poster: Path | None = None
    thumb: Path | None = None
    fanart: Path | None = None


def _relative_to_nfo(target: Path, nfo_path: Path) -> str:
    """库内图片相对 NFO 的路径; 两者不同盘或无法相对化时给绝对路径.

    媒体服务器以 NFO 所在目录为基准解析相对路径; 同目录时是纯文件名, 不同目录时是 ``../`` 形式.
    """
    try:
        return os.path.relpath(target, nfo_path.parent)
    except ValueError:
        # 跨盘 (Windows) 时 relpath 无解, 给绝对路径.
        return str(target)


def _image_ref(path: Path | None, nfo_path: Path) -> str | None:
    """库内附属产物的引用; 文件不存在时返回 None, 由调用方回退到元数据里的地址."""
    if path is None:
        return None
    if not path.is_file():
        return None
    return _relative_to_nfo(path, nfo_path)


def _media_url(url: str | None) -> str | None:
    """元数据里的图片地址, 只放行媒体服务器能取到的形态.

    内部引用 (``/api/resources/<hash>``) 是本机 API 的相对路径, 媒体服务器解析不了 ——
    写进 NFO 等于给一个取不到的值, 不如不写该元素. 站点外链可解析, 原样保留.
    """
    if url is None or url.startswith(f"{RESOURCE_URL_PREFIX}/"):
        return None
    return url


async def write_nfo(
    metadata: Metadata,
    nfo_path: Path,
    options: NfoOptions | None = None,
    image_paths: NfoImagePaths | None = None,
    file_info: FileInfo | None = None,
) -> bool:
    if options is None:
        options = NfoOptions()
    try:
        nfo_path.parent.mkdir(parents=True, exist_ok=True)

        code = StringIO()
        code.write('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n')
        code.write("<movie>\n")

        if metadata.plot:
            # 长文本按纯文本写出: 转义后 "]]>" 不可能出现, CDATA 只带来非法 XML 的风险.
            if options.plot:
                code.write(f"  <plot>{_escape_xml(metadata.plot)}</plot>\n")
            if options.outline:
                if options.outline_summary:
                    summary = _plot_summary(metadata.plot)
                    if summary:
                        code.write(f"  <outline>{_escape_xml(summary)}</outline>\n")
                else:
                    code.write(f"  <outline>{_escape_xml(metadata.plot)}</outline>\n")

        if options.originalplot and metadata.original_plot:
            code.write(f"  <originalplot>{_escape_xml(metadata.original_plot)}</originalplot>\n")

        if metadata.release:
            if options.premiered:
                code.write(f"  <premiered>{metadata.release}</premiered>\n")
            if options.releasedate:
                code.write(f"  <releasedate>{metadata.release}</releasedate>\n")
            if options.year:
                year_match = re.match(r"(\d{4})", metadata.release)
                if year_match:
                    code.write(f"  <year>{year_match.group(1)}</year>\n")

        if options.num and metadata.number:
            code.write(f"  <num>{_escape_xml(metadata.number)}</num>\n")

        title_text: str | None = None
        if metadata.title:
            composed = _compose_title(options.title_format, metadata, title=metadata.title)
            if composed is not None:
                title_text = _escape_xml(composed)
            else:
                title_text = _escape_xml(_title_with_number(metadata.number, metadata.title))
        # originaltitle_source="original" 取原文标题轨 (原文不拼番号), 为空回退 <title> 的值.
        original_title_text: str | None = None
        if options.originaltitle:
            if options.originaltitle_source == "original" and metadata.original_title:
                original_title_text = _escape_xml(metadata.original_title)
            else:
                original_title_text = title_text
        if options.title and title_text:
            code.write(f"  <title>{title_text}</title>\n")
        if options.originaltitle and original_title_text:
            code.write(f"  <originaltitle>{original_title_text}</originaltitle>\n")
        if options.sorttitle and title_text:
            code.write(f"  <sorttitle>{title_text}</sorttitle>\n")

        if options.mpaa and options.mpaa_value:
            code.write(f"  <mpaa>{_escape_xml(options.mpaa_value)}</mpaa>\n")

        if options.actor and metadata.actors:
            for actor in metadata.actors:
                code.write("  <actor>\n")
                code.write(f"    <name>{_escape_xml(actor)}</name>\n")
                code.write("    <type>Actor</type>\n")
                code.write("  </actor>\n")

        if metadata.score is not None:
            if options.score:
                code.write(f"  <rating>{metadata.score}</rating>\n")
            if options.criticrating:
                code.write(f"  <criticrating>{int(metadata.score * 10)}</criticrating>\n")

        if options.runtime and metadata.runtime is not None:
            code.write(f"  <runtime>{metadata.runtime}</runtime>\n")

        if metadata.series and options.series:
            code.write(f"  <series>{_escape_xml(metadata.series)}</series>\n")
        if options.set:
            set_name = _set_collection_name(metadata, options)
            if set_name:
                code.write("  <set>\n")
                code.write(f"    <name>{_escape_xml(set_name)}</name>\n")
                code.write("  </set>\n")

        if metadata.studio:
            if options.studio:
                code.write(f"  <studio>{_escape_xml(metadata.studio)}</studio>\n")
            if options.maker:
                code.write(f"  <maker>{_escape_xml(metadata.studio)}</maker>\n")

        if metadata.publisher:
            if options.publisher:
                code.write(f"  <publisher>{_escape_xml(metadata.publisher)}</publisher>\n")
            if options.label:
                code.write(f"  <label>{_escape_xml(metadata.publisher)}</label>\n")

        if metadata.tags:
            for tag in metadata.tags:
                if not tag:
                    continue
                if options.tag:
                    code.write(f"  <tag>{_escape_xml(tag)}</tag>\n")
                if options.genre:
                    code.write(f"  <genre>{_escape_xml(tag)}</genre>\n")
        if options.tag:
            for tag in _additional_tags(metadata, file_info, options.additional_tags):
                code.write(f"  <tag>{_escape_xml(tag)}</tag>\n")

        poster_ref = _image_ref(image_paths.poster if image_paths else None, nfo_path) or _media_url(
            metadata.poster_url
        )
        if options.poster and poster_ref:
            code.write(f"  <poster>{_escape_xml(poster_ref)}</poster>\n")

        cover_ref = _image_ref(image_paths.thumb if image_paths else None, nfo_path) or _media_url(metadata.thumb_url)
        if options.cover and cover_ref:
            code.write(f"  <cover>{_escape_xml(cover_ref)}</cover>\n")

        # fanart 由 thumb 复制而来, 元数据里没有独立地址 —— 只写库内实际文件, 没有就不写元素.
        fanart_ref = _image_ref(image_paths.fanart if image_paths else None, nfo_path)
        if options.fanart and fanart_ref:
            code.write(f"  <fanart>{_escape_xml(fanart_ref)}</fanart>\n")

        trailer_ref = _media_url(metadata.trailer_url)
        if options.trailer and trailer_ref:
            code.write(f"  <trailer>{_escape_xml(trailer_ref)}</trailer>\n")

        if options.director and metadata.directors:
            for director in metadata.directors:
                code.write(f"  <director>{_escape_xml(director)}</director>\n")

        if options.website and metadata.website:
            code.write(f"  <website>{_escape_xml(metadata.website)}</website>\n")

        if options.external_ids and metadata.external_ids:
            for site, ext_id in metadata.external_ids.items():
                if ext_id:
                    element = _site_id_element(site)
                    code.write(f"  <{element}>{_escape_xml(str(ext_id))}</{element}>\n")

        code.write("</movie>\n")

        async with aiofiles.open(nfo_path, "w", encoding="UTF-8") as f:
            await f.write(code.getvalue())

        logger.debug("nfo written", path=str(nfo_path))
        return True

    except Exception:
        logger.exception("nfo write failed", path=str(nfo_path))
        return False
