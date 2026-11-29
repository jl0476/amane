"""测试 NFO 附属文件生成"""

import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from amane.db.models import Metadata
from amane.media import NfoImagePaths, NfoOptions, write_nfo
from amane.parsing import ContentType, FileInfo
from tests.media.test_nfo_baseline import GOLDEN, full_metadata

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def metadata() -> Metadata:
    return Metadata(
        number="MIDV-123",
        title="Test Title",
        actors=["Actor A", "Actor B"],
        studio="Studio X",
        release="2026-01-15",
        runtime=120,
        tags=["Drama", "Romance"],
        series="Series Y",
        scores={"javdb": 85.0},
        directors=["Director Z"],
    )


@pytest.mark.asyncio(loop_scope="function")
async def test_write_nfo_has_required_fields(tmp_path: Path, metadata: Metadata):
    nfo_path = tmp_path / "MIDV-123.nfo"
    ok = await write_nfo(metadata, nfo_path)
    assert ok is True
    assert nfo_path.exists()
    content = nfo_path.read_text(encoding="utf-8")
    assert "<title>MIDV-123 Test Title</title>" in content
    assert "<num>MIDV-123</num>" in content
    assert "<actor>" in content
    assert "<name>Actor A</name>" in content
    assert "<studio>Studio X</studio>" in content
    assert "<genre>Drama</genre>" in content
    assert "<director>Director Z</director>" in content
    assert "<rating>85.0</rating>" in content
    # 系列使用规范嵌套: <set><name>…</name></set>
    assert "<series>Series Y</series>" in content
    assert "<set>" in content
    assert "<name>Series Y</name>" in content


@pytest.mark.asyncio(loop_scope="function")
async def test_write_nfo_plot_is_plain_text(tmp_path: Path):
    """长文本按纯文本写出: 无 CDATA, HTML 转义, 非法字符剥离, 换行原样保留."""
    plot = "结尾 ]]> 之后 & <标签>\n\n第二段\x0b"
    nfo_path = tmp_path / "PLOT-1.nfo"

    assert await write_nfo(Metadata(number="PLOT-1", title="T", plot=plot), nfo_path) is True

    content = nfo_path.read_text(encoding="utf-8")
    assert "<![CDATA[" not in content
    assert "]]>" not in content
    assert "\x0b" not in content

    root = ET.fromstring(content)
    assert root.findtext("plot") == "结尾 ]]> 之后 & <标签>\n\n第二段"
    assert root.findtext("outline") == root.findtext("plot")


TITLE_CASES: list[tuple[str, str, str]] = [
    ("MIDV-123", "Test Title", "MIDV-123 Test Title"),
    # 来源标题自带番号前缀: 不再重复拼接, 番号统一为条目写法
    ("MIDV-123", "MIDV-123 Test Title", "MIDV-123 Test Title"),
    ("MIDV-123", "midv-123 Test Title", "MIDV-123 Test Title"),
    ("MIDV-123", "MIDV-123【限定】Test", "MIDV-123 【限定】Test"),
    ("MIDV-123", "MIDV-123", "MIDV-123"),
    ("MIDV-123", " MIDV-123   Test Title ", "MIDV-123 Test Title"),
    # 番号后紧跟字母数字: 不是该番号的前缀
    ("ABF-06", "ABF-062 別作品", "ABF-06 ABF-062 別作品"),
    # 清理后的标题仍要转义
    ("MIDV-123", "MIDV-123 A & B", "MIDV-123 A & B"),
]


@pytest.mark.parametrize(("number", "title", "expected"), TITLE_CASES)
@pytest.mark.asyncio(loop_scope="function")
async def test_write_nfo_title_keeps_number_once(tmp_path: Path, number: str, title: str, expected: str) -> None:
    nfo_path = tmp_path / f"{number}.nfo"

    assert await write_nfo(Metadata(number=number, title=title), nfo_path) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [root.findtext(tag) for tag in ("title", "originaltitle", "sorttitle")] == [expected] * 3


# (开关名, 关闭该开关的 NfoOptions, 该开关对应元素的完整标记)
SWITCH_CASES: list[tuple[str, NfoOptions, list[str]]] = [
    ("title", NfoOptions(title=False), ["<title>MIDV-123 Test Title</title>"]),
    ("originaltitle", NfoOptions(originaltitle=False), ["<originaltitle>MIDV-123 Test Title</originaltitle>"]),
    ("sorttitle", NfoOptions(sorttitle=False), ["<sorttitle>MIDV-123 Test Title</sorttitle>"]),
    ("plot", NfoOptions(plot=False), ["<plot>剧情内容第一行\n\n剧情内容第二行</plot>"]),
    ("outline", NfoOptions(outline=False), ["<outline>剧情内容第一行\n\n剧情内容第二行</outline>"]),
    ("actor", NfoOptions(actor=False), ["<actor>", "<name>Actor A</name>", "</actor>"]),
    ("director", NfoOptions(director=False), ["<director>Director Z</director>"]),
    ("premiered", NfoOptions(premiered=False), ["<premiered>2026-01-15</premiered>"]),
    ("releasedate", NfoOptions(releasedate=False), ["<releasedate>2026-01-15</releasedate>"]),
    ("year", NfoOptions(year=False), ["<year>2026</year>"]),
    ("num", NfoOptions(num=False), ["<num>MIDV-123</num>"]),
    ("runtime", NfoOptions(runtime=False), ["<runtime>120</runtime>"]),
    ("score", NfoOptions(score=False), ["<rating>8.5</rating>"]),
    ("criticrating", NfoOptions(criticrating=False), ["<criticrating>85</criticrating>"]),
    ("mpaa", NfoOptions(mpaa=False), ["<mpaa>JP-18+</mpaa>"]),
    ("series", NfoOptions(series=False), ["<series>Series Y</series>"]),
    ("set", NfoOptions(set=False), ["<set>", "<name>Series Y</name>", "</set>"]),
    ("tag", NfoOptions(tag=False), ["<tag>Drama</tag>", "<tag>Romance</tag>"]),
    ("genre", NfoOptions(genre=False), ["<genre>Drama</genre>", "<genre>Romance</genre>"]),
    ("studio", NfoOptions(studio=False), ["<studio>Studio X</studio>"]),
    ("maker", NfoOptions(maker=False), ["<maker>Studio X</maker>"]),
    ("publisher", NfoOptions(publisher=False), ["<publisher>Publisher P</publisher>"]),
    ("label", NfoOptions(label=False), ["<label>Publisher P</label>"]),
    ("poster", NfoOptions(poster=False), ["<poster>https://example.com/poster.jpg</poster>"]),
    ("cover", NfoOptions(cover=False), ["<cover>https://example.com/thumb.jpg</cover>"]),
    ("trailer", NfoOptions(trailer=False), ["<trailer>https://example.com/trailer.mp4</trailer>"]),
    (
        "external_ids",
        NfoOptions(external_ids=False),
        ["<javdbid>ABC123</javdbid>", "<r18id>R001</r18id>"],
    ),
]


@pytest.mark.parametrize(("switch", "off_options", "markers"), SWITCH_CASES)
@pytest.mark.asyncio(loop_scope="function")
async def test_every_switch_off_removes_element(
    tmp_path: Path, switch: str, off_options: NfoOptions, markers: list[str]
) -> None:
    """开关开启 (默认) 时元素出现, 关闭后对应元素整段消失."""
    on_path = tmp_path / f"{switch}-on.nfo"
    off_path = tmp_path / f"{switch}-off.nfo"

    assert await write_nfo(full_metadata(), on_path, NfoOptions()) is True
    assert await write_nfo(full_metadata(), off_path, off_options) is True

    on_content = on_path.read_text(encoding="utf-8")
    off_content = off_path.read_text(encoding="utf-8")
    for marker in markers:
        assert marker in on_content
        assert marker not in off_content


# 当前无数据来源的开关: 开启也不产生元素 (输出规则表: 为空时不写)
SOURCELESS_SWITCHES: list[tuple[str, NfoOptions]] = [
    ("votes", NfoOptions(votes=True)),
    ("country", NfoOptions(country=True)),
    ("customrating", NfoOptions(customrating=True)),
]


@pytest.mark.parametrize(("switch", "on_options"), SOURCELESS_SWITCHES, ids=[name for name, _ in SOURCELESS_SWITCHES])
@pytest.mark.asyncio(loop_scope="function")
async def test_sourceless_switch_never_writes_element(tmp_path: Path, switch: str, on_options: NfoOptions) -> None:
    nfo_path = tmp_path / f"{switch}.nfo"

    assert await write_nfo(full_metadata(), nfo_path, on_options) is True

    assert f"<{switch}>" not in nfo_path.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="function")
async def test_default_options_match_golden(tmp_path: Path) -> None:
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(full_metadata(), nfo_path, NfoOptions()) is True

    assert nfo_path.read_text(encoding="utf-8") == GOLDEN


@pytest.mark.asyncio(loop_scope="function")
async def test_all_element_switches_off_writes_skeleton(tmp_path: Path) -> None:
    options = NfoOptions(
        title=False,
        originaltitle=False,
        sorttitle=False,
        plot=False,
        outline=False,
        actor=False,
        director=False,
        premiered=False,
        releasedate=False,
        year=False,
        num=False,
        runtime=False,
        score=False,
        criticrating=False,
        mpaa=False,
        series=False,
        set=False,
        tag=False,
        genre=False,
        studio=False,
        maker=False,
        publisher=False,
        label=False,
        poster=False,
        cover=False,
        trailer=False,
        external_ids=False,
    )
    nfo_path = tmp_path / "skeleton.nfo"

    assert await write_nfo(full_metadata(), nfo_path, options) is True

    assert (
        nfo_path.read_text(encoding="utf-8")
        == '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<movie>\n</movie>\n'
    )


@pytest.mark.asyncio(loop_scope="function")
async def test_mpaa_value_renders_configured_text(tmp_path: Path) -> None:
    nfo_path = tmp_path / "mpaa.nfo"

    assert await write_nfo(full_metadata(), nfo_path, NfoOptions(mpaa_value="R-15")) is True

    assert "<mpaa>R-15</mpaa>" in nfo_path.read_text(encoding="utf-8")


def test_unknown_field_rejected() -> None:
    with pytest.raises(ValidationError):
        NfoOptions.model_validate({"unrelated": True})


def test_invalid_originaltitle_source_rejected() -> None:
    with pytest.raises(ValidationError):
        NfoOptions.model_validate({"originaltitle_source": "both"})


# (additional_tags 字典, file_info, 预期的 <tag> 元素文本序列)
_SITE_TAGS = ["Drama", "Romance"]


def _file_info(**overrides: object) -> FileInfo:
    values: dict[str, object] = {
        "number": "MIDV-123",
        "content_type": ContentType.CENSORED,
        "prefix": "MIDV",
        "mosaic": None,
        "definition": None,
    }
    values.update(overrides)
    return FileInfo(**values)  # type: ignore[arg-type]


ADDITIONAL_TAG_CASES: list[tuple[dict[str, object], FileInfo | None, list[str]]] = [
    # 默认全关: 只有站点标签, 输出与旧版逐字节一致
    ({}, None, _SITE_TAGS),
    # 字面标签 (旧 list 配置迁移后的形态); 空串项跳过 (旧配置兼容口径)
    ({"literal": ["中文字幕", "1080p"]}, None, [*_SITE_TAGS, "中文字幕", "1080p"]),
    ({"literal": ["", "中文字幕"]}, None, [*_SITE_TAGS, "中文字幕"]),
    # 逐类动态来源: 番号前缀 / 演员
    ({"serial_name": True}, None, [*_SITE_TAGS, "MIDV"]),
    ({"actors": True}, None, [*_SITE_TAGS, "Actor A", "Actor B"]),
    # 文件级来源: 分辨率 / 马赛克 (无码 / 破解 / 流出; 无标记不写) / 中字
    ({"resolution": True}, _file_info(definition="1080p"), [*_SITE_TAGS, "1080p"]),
    ({"resolution": True}, _file_info(), _SITE_TAGS),
    ({"mosaic": True}, _file_info(mosaic="cracked"), [*_SITE_TAGS, "破解"]),
    ({"mosaic": True}, _file_info(mosaic="leaked"), [*_SITE_TAGS, "流出"]),
    ({"mosaic": True}, _file_info(mosaic="uncensored"), [*_SITE_TAGS, "无码"]),
    ({"mosaic": True}, _file_info(), _SITE_TAGS),
    ({"has_subtitle": True}, _file_info(has_subtitle_in_name=True), [*_SITE_TAGS, "中文字幕"]),
    ({"has_subtitle": True}, _file_info(has_external_subtitle=True), [*_SITE_TAGS, "中文字幕"]),
    ({"has_subtitle": True}, _file_info(), _SITE_TAGS),
    # 标量模板类
    ({"series": True}, None, [*_SITE_TAGS, "系列: Series Y"]),
    ({"studio": True}, None, [*_SITE_TAGS, "片商: Studio X"]),
    ({"publisher": True}, None, [*_SITE_TAGS, "发行: Publisher P"]),
    # 模板无占位符: 字面原样
    ({"series": True, "series_format": "系列Y"}, None, [*_SITE_TAGS, "系列Y"]),
    # file_info 缺席: 文件级三类全部不写, 条目级照常
    (
        {"serial_name": True, "resolution": True, "mosaic": True, "has_subtitle": True},
        None,
        [*_SITE_TAGS, "MIDV"],
    ),
]


@pytest.mark.parametrize(
    ("additional", "file_info", "expected_tags"),
    ADDITIONAL_TAG_CASES,
    ids=[
        "default-off",
        "literal",
        "literal-skip-empty",
        "serial-name",
        "actors",
        "resolution",
        "resolution-missing",
        "mosaic-cracked",
        "mosaic-leaked",
        "mosaic-uncensored",
        "mosaic-missing",
        "subtitle-in-name",
        "subtitle-external",
        "subtitle-missing",
        "series-template",
        "studio-template",
        "publisher-template",
        "template-no-placeholder",
        "file-info-absent",
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_additional_tags_appended_as_tag_elements(
    tmp_path: Path,
    additional: dict[str, object],
    file_info: FileInfo | None,
    expected_tags: list[str],
) -> None:
    nfo_path = tmp_path / "tags.nfo"

    options = NfoOptions.model_validate({"additional_tags": additional})
    assert await write_nfo(full_metadata(), nfo_path, options, file_info=file_info) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [element.text for element in root.findall("tag")] == expected_tags


@pytest.mark.asyncio(loop_scope="function")
async def test_additional_tags_all_on_full_order(tmp_path: Path) -> None:
    """全开关叠加: 输出顺序固定为 站点 → 番号前缀 → 演员 → 分辨率 → 马赛克 → 中字 → 系列 → 片商 → 发行 → 字面."""
    nfo_path = tmp_path / "all.nfo"
    options = NfoOptions.model_validate(
        {
            "additional_tags": {
                "serial_name": True,
                "actors": True,
                "resolution": True,
                "mosaic": True,
                "has_subtitle": True,
                "series": True,
                "studio": True,
                "publisher": True,
                "literal": ["字面"],
            }
        }
    )
    file_info = _file_info(definition="1080p", mosaic="cracked", has_subtitle_in_name=True)

    assert await write_nfo(full_metadata(), nfo_path, options, file_info=file_info) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [element.text for element in root.findall("tag")] == [
        *_SITE_TAGS,
        "MIDV",
        "Actor A",
        "Actor B",
        "1080p",
        "破解",
        "中文字幕",
        "系列: Series Y",
        "片商: Studio X",
        "发行: Publisher P",
        "字面",
    ]


@pytest.mark.asyncio(loop_scope="function")
async def test_additional_tags_skip_when_source_empty(tmp_path: Path) -> None:
    """标量来源为空的条目: 开关打开也不写该 tag (系列缺失)."""
    nfo_path = tmp_path / "empty.nfo"
    metadata = full_metadata()
    metadata.series = None

    options = NfoOptions.model_validate({"additional_tags": {"series": True}})
    assert await write_nfo(metadata, nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [element.text for element in root.findall("tag")] == _SITE_TAGS


@pytest.mark.asyncio(loop_scope="function")
async def test_serial_name_skips_prefixless_number(tmp_path: Path) -> None:
    """番号拆不出前缀 (纯数字等特殊形态) 时番号前缀 tag 不写."""
    nfo_path = tmp_path / "prefixless.nfo"
    metadata = full_metadata()
    metadata.number = "123456"

    options = NfoOptions.model_validate({"additional_tags": {"serial_name": True}})
    assert await write_nfo(metadata, nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [element.text for element in root.findall("tag")] == _SITE_TAGS


@pytest.mark.asyncio(loop_scope="function")
async def test_tag_switch_off_hides_all_tags(tmp_path: Path) -> None:
    """关 tag 开关时元数据标签与附加标签都不出现 (tag=False 是顶层元素开关)."""
    nfo_path = tmp_path / "switch-off.nfo"

    options = NfoOptions.model_validate({"tag": False, "additional_tags": {"literal": ["中文字幕"]}})
    assert await write_nfo(full_metadata(), nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [element.text for element in root.findall("tag")] == []


@pytest.mark.asyncio(loop_scope="function")
async def test_additional_tags_do_not_extend_genre(tmp_path: Path) -> None:
    nfo_path = tmp_path / "genre.nfo"

    options = NfoOptions.model_validate({"additional_tags": {"literal": ["中文字幕"]}})
    assert await write_nfo(full_metadata(), nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert [element.text for element in root.findall("genre")] == ["Drama", "Romance"]


@pytest.mark.asyncio(loop_scope="function")
async def test_mpaa_value_escapes_xml_special_chars(tmp_path: Path) -> None:
    nfo_path = tmp_path / "mpaa.nfo"

    assert await write_nfo(full_metadata(), nfo_path, NfoOptions(mpaa_value="R-15 & <未定>")) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("mpaa") == "R-15 & <未定>"


# (NfoOptions, 元数据字段覆盖, 预期 <originaltitle> 文本; None 表示不写)
ORIGINAL_TITLE_CASES: list[tuple[NfoOptions, dict[str, str | None], str | None]] = [
    # 默认 source="title": 原文非空也不读, 仍取 <title> 的值
    (NfoOptions(), {"original_title": "オリジナルタイトル"}, "MIDV-123 Test Title"),
    (NfoOptions(originaltitle_source="original"), {"original_title": "オリジナルタイトル"}, "オリジナルタイトル"),
    (NfoOptions(originaltitle_source="original"), {"original_title": None}, "MIDV-123 Test Title"),
    (NfoOptions(originaltitle_source="original"), {"original_title": ""}, "MIDV-123 Test Title"),
    (NfoOptions(originaltitle_source="original"), {"original_title": "A & B"}, "A & B"),
    # 原文标题不拼番号, 与 <title> 的拼接口径不同
    (NfoOptions(originaltitle_source="original"), {"original_title": "オリジナルタイトル"}, "オリジナルタイトル"),
    # 无标题时原文独立写出; 标题与原文皆空则整段不写
    (
        NfoOptions(originaltitle_source="original"),
        {"title": None, "original_title": "オリジナルタイトル"},
        "オリジナルタイトル",
    ),
    (NfoOptions(originaltitle_source="original"), {"title": None, "original_title": None}, None),
]

ORIGINAL_TITLE_IDS = [
    "default-ignores-original",
    "original",
    "original-none-falls-back",
    "original-empty-falls-back",
    "original-escaped",
    "original-keeps-raw",
    "original-without-title",
    "original-and-title-empty",
]


@pytest.mark.parametrize(("options", "overrides", "expected"), ORIGINAL_TITLE_CASES, ids=ORIGINAL_TITLE_IDS)
@pytest.mark.asyncio(loop_scope="function")
async def test_originaltitle_source_selects_content_track(
    tmp_path: Path, options: NfoOptions, overrides: dict[str, str | None], expected: str | None
) -> None:
    """originaltitle_source 决定取值轨: "original" 取原文标题, 为空回退 <title> 的值."""
    entry = Metadata(number="MIDV-123", title="Test Title").model_copy(update=overrides)
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(entry, nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("originaltitle") == expected


# (元素名, NfoOptions, 元数据字段覆盖, 预期元素文本; None 表示不写)
OPT_IN_FIELD_CASES: list[tuple[str, NfoOptions, dict[str, str | None], str | None]] = [
    ("originalplot", NfoOptions(), {"original_plot": "原文剧情"}, None),
    ("originalplot", NfoOptions(originalplot=True), {"original_plot": "原文剧情"}, "原文剧情"),
    ("originalplot", NfoOptions(originalplot=True), {"original_plot": None}, None),
    ("originalplot", NfoOptions(originalplot=True), {"original_plot": ""}, None),
    ("originalplot", NfoOptions(originalplot=True), {"original_plot": "A & <B>"}, "A & <B>"),
    ("website", NfoOptions(), {"website": "https://example.com/page"}, None),
    ("website", NfoOptions(website=True), {"website": "https://example.com/page"}, "https://example.com/page"),
    ("website", NfoOptions(website=True), {"website": None}, None),
    ("website", NfoOptions(website=True), {"website": ""}, None),
]

OPT_IN_FIELD_IDS = [
    "originalplot-off-by-default",
    "originalplot-on",
    "originalplot-none",
    "originalplot-empty",
    "originalplot-escaped",
    "website-off-by-default",
    "website-on",
    "website-none",
    "website-empty",
]


@pytest.mark.parametrize(("element", "options", "overrides", "expected"), OPT_IN_FIELD_CASES, ids=OPT_IN_FIELD_IDS)
@pytest.mark.asyncio(loop_scope="function")
async def test_opt_in_field_written_only_when_enabled_and_non_empty(
    tmp_path: Path, element: str, options: NfoOptions, overrides: dict[str, str | None], expected: str | None
) -> None:
    """originalplot / website 默认关闭, 开启且有值才写."""
    entry = Metadata(number="MIDV-123", title="Test Title").model_copy(update=overrides)
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(entry, nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext(element) == expected


# (external_ids, 预期元素名, 预期文本; None 表示不写)
SITE_ID_CASES: list[tuple[dict[str, str], str, str | None]] = [
    # 多语言 cache_key 的 ``:`` 替换为 ``_``, 否则 <r18dev:jpid> 是未绑定前缀的非法 XML
    ({"r18dev:jp": "x"}, "r18dev_jp_id", "x"),
    ({"javdb": "ABC123"}, "javdbid", "ABC123"),
    ({"a b:c": "x"}, "a_b_c_id", "x"),
    # 键整体非法: 两个 ``_`` 来自键, 一个来自与 ``id`` 的分段
    ({"日本": "x"}, "___id", "x"),
    ({"r18dev:jp": ""}, "r18dev_jp_id", None),
]

SITE_ID_IDS = ["multilingual-colon", "plain-key-unchanged", "space-and-colon", "non-ascii", "empty-value"]


@pytest.mark.parametrize(("external_ids", "element", "expected"), SITE_ID_CASES, ids=SITE_ID_IDS)
@pytest.mark.asyncio(loop_scope="function")
async def test_site_id_element_name_sanitized(
    tmp_path: Path, external_ids: dict[str, str], element: str, expected: str | None
) -> None:
    """<{site}id> 元素名里的非 XML 名称字符替换为 _; ElementTree 能解析即名称合法."""
    entry = Metadata(number="MIDV-123", title="Test Title", external_ids=external_ids)
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(entry, nfo_path) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext(element) == expected


# (plot, 预期 <outline> 文本; None 表示不写)
SUMMARY_CASES: list[tuple[str, str | None]] = [
    ("第一句。第二句。第三句", "第一句"),
    ("第一句！第二句。第三句", "第一句"),
    ("第一句？第二句", "第一句"),
    ("第一行\n第二行", "第一行"),
    # 半角句点不是分隔符: ``vol.1`` 这类写法不截断
    ("vol.1 的剧情", "vol.1 的剧情"),
    ("没有分隔符", "没有分隔符"),
    # 123 字节: 截断点落在第 41 个字符内部, 回退到完整字符
    ("あ" * 41, "あ" * 40),
    ("a" * 130, "a" * 120),
    ("あ" * 40, "あ" * 40),
    # 分隔符前无内容: 摘要为空不写
    ("\n第二行", None),
    ("。第一句", None),
    # 分隔符前的空白原样保留
    ("第一句 。第二句", "第一句 "),
]

SUMMARY_IDS = [
    "period",
    "exclamation-first",
    "question",
    "newline",
    "ascii-dot-kept",
    "short-no-separator",
    "multibyte-cut-inside",
    "ascii-cut",
    "exact-120-bytes",
    "empty-after-leading-newline",
    "empty-after-leading-period",
    "trailing-space-kept",
]


@pytest.mark.parametrize(("plot", "expected"), SUMMARY_CASES, ids=SUMMARY_IDS)
@pytest.mark.asyncio(loop_scope="function")
async def test_outline_summary_takes_first_sentence(tmp_path: Path, plot: str, expected: str | None) -> None:
    """outline_summary=True 时 outline 取摘要; plot 全文不受影响."""
    entry = Metadata(number="MIDV-123", title="Test Title", plot=plot)
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(entry, nfo_path, NfoOptions(outline_summary=True)) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("outline") == expected
    assert root.findtext("plot") == plot


# (元素名, 元数据字段覆盖, NfoOptions): 取值为空串时整段不写 (输出规则表「为空时: 不写」)
EMPTY_VALUE_CASES: list[tuple[str, dict[str, str | None], NfoOptions]] = [
    ("num", {"number": ""}, NfoOptions()),
    ("mpaa", {}, NfoOptions(mpaa_value="")),
]


@pytest.mark.parametrize(
    ("element", "overrides", "options"), EMPTY_VALUE_CASES, ids=["empty-number", "empty-mpaa-value"]
)
@pytest.mark.asyncio(loop_scope="function")
async def test_empty_value_writes_no_element(
    tmp_path: Path, element: str, overrides: dict[str, str | None], options: NfoOptions
) -> None:
    entry = Metadata(number="MIDV-123", title="Test Title").model_copy(update=overrides)
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(entry, nfo_path, options) is True

    assert f"<{element}>" not in nfo_path.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="function")
async def test_default_options_ignore_original_fields(tmp_path: Path) -> None:
    """含原文字段的条目在默认开关下输出与基准逐字节一致: 默认值不读 original_title / original_plot / website."""
    entry = full_metadata().model_copy(
        update={
            "original_title": "オリジナルタイトル",
            "original_plot": "オリジナル剧情第一行",
            "website": "https://example.com/page",
        }
    )
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(entry, nfo_path, NfoOptions()) is True

    assert nfo_path.read_text(encoding="utf-8") == GOLDEN


@pytest.mark.asyncio(loop_scope="function")
@pytest.mark.parametrize(
    ("options", "expected_name", "expect_set"),
    [
        (NfoOptions(), "Series Y", True),
        (NfoOptions(set_by_actress=True), "Actor A", True),
        (NfoOptions(set_by_serial_name=True), "MIDV", True),
        (NfoOptions(set_by_actress=True, set_by_serial_name=True), "Actor A", True),
    ],
)
async def test_set_collection_source_selection(
    tmp_path: Path, options: NfoOptions, expected_name: str, expect_set: bool
) -> None:
    """<set><name> 按 set_by_* 顺序选来源: 演员首位 → 番号前缀 → 系列 (联合审核 P2)."""
    meta = full_metadata().model_copy(update={"actors": ["Actor A", "Actor B"]})
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(meta, nfo_path, options) is True

    content = nfo_path.read_text(encoding="utf-8")
    assert (f"<name>{expected_name}</name>" in content) is expect_set


@pytest.mark.asyncio(loop_scope="function")
async def test_set_sources_all_empty_writes_no_set(tmp_path: Path) -> None:
    """set_by_actress 开启但无演员、无系列 → 无可用来源, 不写 <set>."""
    meta = full_metadata().model_copy(update={"actors": [], "series": None})
    nfo_path = tmp_path / "MIDV-123.nfo"

    assert await write_nfo(meta, nfo_path, NfoOptions(set_by_actress=True)) is True

    assert "<set>" not in nfo_path.read_text(encoding="utf-8")


# --- 图片元素写库内文件引用 (P2-R1-02) ---


@pytest.mark.asyncio(loop_scope="function")
async def test_image_elements_write_library_file_paths(tmp_path: Path, metadata: Metadata) -> None:
    """图片元素写库内实际文件 (相对 NFO), 不写元数据里的内部引用或站点外链.

    元数据里的图片地址是内部引用 (``/api/resources/<hash>``) 或站点外链 —— 前者对本机 API
    有意义, 后者让媒体服务器每次重新下载; 两者都不是媒体服务器能消费的文件引用.
    """
    meta = metadata.model_copy(
        update={
            "poster_urls": ["/api/resources/950af6251838cb41"],
            "thumb_urls": ["/api/resources/62ac13aa4d148218"],
        }
    )
    nfo_path = tmp_path / "MIDV-123.nfo"
    poster = tmp_path / "MIDV-123-poster.jpg"
    thumb = tmp_path / "MIDV-123-thumb.jpg"
    poster.write_bytes(b"x")
    thumb.write_bytes(b"x")

    ok = await write_nfo(meta, nfo_path, image_paths=NfoImagePaths(poster=poster, thumb=thumb))
    assert ok is True

    content = nfo_path.read_text(encoding="utf-8")
    assert "<poster>MIDV-123-poster.jpg</poster>" in content
    assert "<cover>MIDV-123-thumb.jpg</cover>" in content
    assert "/api/resources/" not in content


@pytest.mark.asyncio(loop_scope="function")
async def test_image_elements_fall_back_when_file_absent(tmp_path: Path, metadata: Metadata) -> None:
    """库内文件不存在时回退到元数据里的地址, 不写空元素."""
    meta = metadata.model_copy(update={"poster_urls": ["https://example.com/poster.jpg"]})
    nfo_path = tmp_path / "MIDV-123.nfo"

    ok = await write_nfo(
        meta,
        nfo_path,
        image_paths=NfoImagePaths(poster=tmp_path / "missing.jpg"),
    )
    assert ok is True

    content = nfo_path.read_text(encoding="utf-8")
    assert "<poster>https://example.com/poster.jpg</poster>" in content


@pytest.mark.asyncio(loop_scope="function")
async def test_image_elements_relative_to_nfo_directory(tmp_path: Path, metadata: Metadata) -> None:
    """图片与 NFO 不同目录时写相对 NFO 的路径 (``../`` 形式), 不是绝对路径."""
    nfo_dir = tmp_path / "meta"
    img_dir = tmp_path / "media"
    nfo_dir.mkdir()
    img_dir.mkdir()
    nfo_path = nfo_dir / "MIDV-123.nfo"
    poster = img_dir / "MIDV-123-poster.jpg"
    poster.write_bytes(b"x")

    ok = await write_nfo(metadata, nfo_path, image_paths=NfoImagePaths(poster=poster))
    assert ok is True

    content = nfo_path.read_text(encoding="utf-8")
    assert "<poster>../media/MIDV-123-poster.jpg</poster>" in content


# --- fanart 元素: 只写库内文件, 无元数据回退 ---


@pytest.mark.asyncio(loop_scope="function")
async def test_fanart_element_written_from_library_file(tmp_path: Path, metadata: Metadata) -> None:
    """fanart 有库内文件时写相对 NFO 的路径."""
    nfo_path = tmp_path / "MIDV-123.nfo"
    fanart = tmp_path / "MIDV-123-fanart.jpg"
    fanart.write_bytes(b"x")

    ok = await write_nfo(metadata, nfo_path, image_paths=NfoImagePaths(fanart=fanart))
    assert ok is True

    assert "<fanart>MIDV-123-fanart.jpg</fanart>" in nfo_path.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="function")
async def test_fanart_absent_when_file_missing(tmp_path: Path, metadata: Metadata) -> None:
    """fanart 文件不存在时不写元素 —— 与 poster / cover 不同, 它没有元数据地址可回退."""
    nfo_path = tmp_path / "MIDV-123.nfo"

    ok = await write_nfo(metadata, nfo_path, image_paths=NfoImagePaths(fanart=tmp_path / "missing.jpg"))
    assert ok is True

    assert "<fanart>" not in nfo_path.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="function")
async def test_fanart_switch_off_removes_element(tmp_path: Path, metadata: Metadata) -> None:
    """开关关闭时不写 fanart, 即使库内文件存在."""
    nfo_path = tmp_path / "MIDV-123.nfo"
    fanart = tmp_path / "MIDV-123-fanart.jpg"
    fanart.write_bytes(b"x")

    ok = await write_nfo(metadata, nfo_path, NfoOptions(fanart=False), image_paths=NfoImagePaths(fanart=fanart))
    assert ok is True

    assert "<fanart>" not in nfo_path.read_text(encoding="utf-8")


# --- 回退不得写内部引用 (P2-R2-01) ---


@pytest.mark.asyncio(loop_scope="function")
async def test_internal_ref_not_written_when_image_missing(tmp_path: Path, metadata: Metadata) -> None:
    """库内文件缺失且元数据是内部引用时, 跳过元素而不是写 /api/resources/<hash>.

    内部引用是本机 API 的相对路径, 媒体服务器解析不了 —— 写进 NFO 等于给一个取不到的值.
    """
    meta = metadata.model_copy(
        update={
            "poster_urls": ["/api/resources/950af6251838cb41"],
            "thumb_urls": ["/api/resources/62ac13aa4d148218"],
        }
    )
    nfo_path = tmp_path / "MIDV-123.nfo"

    ok = await write_nfo(
        meta,
        nfo_path,
        image_paths=NfoImagePaths(poster=tmp_path / "missing.jpg", thumb=tmp_path / "missing.jpg"),
    )
    assert ok is True

    content = nfo_path.read_text(encoding="utf-8")
    assert "<poster>" not in content
    assert "<cover>" not in content
    assert "/api/resources/" not in content


@pytest.mark.asyncio(loop_scope="function")
async def test_external_url_still_written_when_image_missing(tmp_path: Path, metadata: Metadata) -> None:
    """库内文件缺失但元数据是站点外链时, 仍写外链 —— 媒体服务器能取到."""
    meta = metadata.model_copy(update={"poster_urls": ["https://example.com/poster.jpg"]})
    nfo_path = tmp_path / "MIDV-123.nfo"

    ok = await write_nfo(meta, nfo_path, image_paths=NfoImagePaths(poster=tmp_path / "missing.jpg"))
    assert ok is True

    assert "<poster>https://example.com/poster.jpg</poster>" in nfo_path.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="function")
async def test_trailer_internal_ref_not_written(tmp_path: Path, metadata: Metadata) -> None:
    """预告片的内部引用同样不写进 NFO —— 与图片元素同口径."""
    meta = metadata.model_copy(update={"trailer_urls": ["/api/resources/tr1"]})
    nfo_path = tmp_path / "MIDV-123.nfo"

    ok = await write_nfo(meta, nfo_path)
    assert ok is True

    assert "<trailer>" not in nfo_path.read_text(encoding="utf-8")


@pytest.mark.asyncio(loop_scope="function")
async def test_trailer_external_url_written(tmp_path: Path, metadata: Metadata) -> None:
    """预告片外链仍写 —— 媒体服务器能取到."""
    meta = metadata.model_copy(update={"trailer_urls": ["https://s/t.mp4"]})
    nfo_path = tmp_path / "MIDV-123.nfo"

    ok = await write_nfo(meta, nfo_path)
    assert ok is True

    assert "<trailer>https://s/t.mp4</trailer>" in nfo_path.read_text(encoding="utf-8")


# (title_format, 预期 <title> 文本; metadata 为 full_metadata(): number=MIDV-123, actors=[Actor A, Actor B], title=Test Title)
TITLE_FORMAT_CASES: list[tuple[str, str]] = [
    pytest.param("{actor} {number} {title}", "Actor A MIDV-123 Test Title", id="mdc-style"),
    pytest.param("{number} {title}", "MIDV-123 Test Title", id="number-first"),
    pytest.param("{title}", "Test Title", id="title-only"),
    # 多演员取首位
    pytest.param("[{actor}] {title}", "[Actor A] Test Title", id="first-actor"),
    # 来源缺失按空串代入, 多余空格折叠
    pytest.param("{actor} / {number}", "Actor A / MIDV-123", id="no-title"),
]
"""title_format 各占位符与来源缺失边界."""


@pytest.mark.parametrize(("title_format", "expected_title"), TITLE_FORMAT_CASES)
@pytest.mark.asyncio(loop_scope="function")
async def test_title_format_template(tmp_path: Path, title_format: str, expected_title: str) -> None:
    """模板占位符逐个代入; 缺来源的段以空串代入并折叠空格."""
    nfo_path = tmp_path / "t.nfo"
    options = NfoOptions.model_validate({"title_format": title_format})

    assert await write_nfo(full_metadata(), nfo_path, options) is True

    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("title") == expected_title


@pytest.mark.asyncio(loop_scope="function")
async def test_title_format_none_keeps_legacy_rule(tmp_path: Path) -> None:
    """title_format 缺省 (None) 走「番号 空格 标题」现行规则, 且标题以番号开头时不再重复."""
    nfo_path = tmp_path / "legacy.nfo"
    metadata = full_metadata()
    metadata.title = "MIDV-123 Test Title"

    assert await write_nfo(metadata, nfo_path) is True
    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("title") == "MIDV-123 Test Title"


@pytest.mark.asyncio(loop_scope="function")
async def test_title_format_escapes_xml(tmp_path: Path) -> None:
    """代入的演员名含 XML 特殊字符时照常转义."""
    nfo_path = tmp_path / "esc.nfo"
    metadata = full_metadata()
    metadata.actors = ["A&B <C>"]

    options = NfoOptions.model_validate({"title_format": "{actor} {title}"})
    assert await write_nfo(metadata, nfo_path, options) is True
    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("title") == "A&B <C> Test Title"


@pytest.mark.asyncio(loop_scope="function")
async def test_title_format_all_empty_skips_element(tmp_path: Path) -> None:
    """组合结果全空 (模板只有缺失来源的段) → 标题元素不写."""
    nfo_path = tmp_path / "empty.nfo"
    metadata = full_metadata()
    metadata.actors = []

    options = NfoOptions.model_validate({"title_format": "{actor}"})
    assert await write_nfo(metadata, nfo_path, options) is True
    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    assert root.findtext("title") is None


@pytest.mark.asyncio(loop_scope="function")
async def test_title_format_flows_into_sorttitle(tmp_path: Path) -> None:
    """sorttitle / originaltitle 与 title 同轨: 用组合后的同一文本."""
    nfo_path = tmp_path / "sort.nfo"

    options = NfoOptions.model_validate({"title_format": "{actor} {number} {title}"})
    assert await write_nfo(full_metadata(), nfo_path, options) is True
    root = ET.fromstring(nfo_path.read_text(encoding="utf-8"))
    expected = "Actor A MIDV-123 Test Title"
    assert root.findtext("sorttitle") == expected
    assert root.findtext("originaltitle") == expected
