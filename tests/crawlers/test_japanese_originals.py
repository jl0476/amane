"""原文双轨三元组的单元测试: 日文源给的 title / plot 换算成 original 字段与语言声明.

站点集成测试 (mgstage / prestige) 上游重写后不再覆盖本功能, 这里按函数口径补齐.
"""

from amane.crawlers.models import japanese_originals


def test_both_fields_declared_as_jp() -> None:
    original_title, original_plot, languages = japanese_originals("タイトル", "あらすじ")
    assert original_title == "タイトル"
    assert original_plot == "あらすじ"
    assert languages == {"original_title": "jp", "original_plot": "jp"}


def test_missing_field_is_not_declared() -> None:
    """只给 title 时只声明 title, plot 留给后续来源补位 (宁缺勿猜)."""
    original_title, original_plot, languages = japanese_originals("タイトル", None)
    assert original_title == "タイトル"
    assert original_plot is None
    assert languages == {"original_title": "jp"}


def test_blank_is_treated_as_missing() -> None:
    """空白视为缺省: 净形为空的字段不声明语言."""
    original_title, original_plot, languages = japanese_originals("  ", "あらすじ")
    assert original_title is None
    assert original_plot == "あらすじ"
    assert languages == {"original_plot": "jp"}


def test_nothing_given_returns_none_triple() -> None:
    assert japanese_originals(None, None) == (None, None, None)
