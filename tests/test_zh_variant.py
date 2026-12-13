"""Unit tests for Chinese variant normalization, markup and HTML conversion."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.utils import translation

from common.zh_variant import (
    ZH_VARIANTS,
    convert_html,
    convert_markup,
    convert_text,
    language_options,
    normalize_variant,
    script_language_for,
    variant_for_request,
    variant_label,
    zhconv_code_for,
)


@pytest.mark.parametrize("code", ZH_VARIANTS)
def test_every_standard_chinese_code_normalizes_to_itself(code):
    """The advertised matrix is stable and case/underscore tolerant."""
    assert normalize_variant(code) == code
    assert normalize_variant(code.upper().replace("-", "_")) == code


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("zh-hant-xx", "zh-hant"),
        ("zh-hant-cn", "zh-hant"),
        ("zh-hans-tw", "zh-hans"),
        ("zh-xx", "zh-hans"),
        ("zh-cn-extra", "zh-hans"),
        ("zh-hk-extra", "zh-hant"),
    ],
)
def test_unknown_chinese_codes_fall_back_by_script_or_region(code, expected):
    """Unknown zh-* tags choose a script from their subtags."""
    assert normalize_variant(code) == expected


@pytest.mark.parametrize("code", ["en", "en-US", "ja", "fr", "tlh", "", None])
def test_non_chinese_codes_are_a_no_op(code):
    """Non-Chinese configured languages are never converted."""
    assert normalize_variant(code) is None
    assert script_language_for(code) is None
    assert zhconv_code_for(code) is None
    assert convert_text("软件", code) == "软件"


def test_script_and_converter_codes():
    """Regional codes keep their variant but share the right script and table."""
    assert script_language_for("zh-tw") == "zh-hant"
    assert script_language_for("zh-sg") == "zh-hans"
    assert zhconv_code_for("zh-my") == "zh-sg"
    assert zhconv_code_for("zh-mo") == "zh-hk"
    assert zhconv_code_for("zh-hant-hk") == "zh-hk"
    assert zhconv_code_for("zh") == "zh-hans"


def test_convert_text_handles_script_and_regional_vocabulary():
    """Conversion moves both script and regional terms."""
    # ``zh-hans`` is character-level (體 -> 体); ``zh-cn`` also maps vocabulary.
    assert convert_text("軟體", "zh-hans") == "软体"
    assert convert_text("軟體", "zh-cn") == "软件"
    assert convert_text("软件", "zh-hant") == "軟件"
    assert convert_text("软件", "zh-cn") == "软件"
    assert convert_text("软件", "zh-tw") == "軟體"
    assert convert_text("鼠标", "zh-tw") == "滑鼠"
    assert convert_text("打印机", "zh-tw") == "印表機"
    assert convert_text("打印机", "zh-cn") == "打印机"


def test_convert_text_is_idempotent():
    """A second conversion to the same target does not keep changing text."""
    once = convert_text("软件 鼠标 网络", "zh-tw")
    assert convert_text(once, "zh-tw") == once


def test_bare_conversion_markup():
    """``-{text}-`` converts its body to the target variant."""
    assert convert_markup("-{软件}-", "zh-tw") == "軟體"
    assert convert_markup("-{軟體}-", "zh-cn") == "软件"
    assert convert_markup("-{软件}-", "en") == "-{软件}-"


def test_variant_selection_and_family_fallback():
    """Selection uses exact codes, then the script family, then the default."""
    selection = "-{zh-hans:软件;zh-hant:軟體;zh-cn:软件;zh-tw:軟體;zh-hk:軟件;}-"
    assert convert_markup(selection, "zh-tw") == "軟體"
    assert convert_markup(selection, "zh-cn") == "软件"
    assert convert_markup(selection, "zh-hk") == "軟件"
    assert convert_markup(selection, "zh-hant") == "軟體"
    assert convert_markup("-{zh-hans:简体;zh-hant:繁體;}-", "zh-tw") == "繁體"
    assert convert_markup("-{zh-hans:简体;中文}-", "zh-tw") == "中文"


def test_hidden_and_application_rules_apply_without_emitting():
    """``H`` and ``A`` define page-scoped rules but render nothing."""
    hidden = "-{H|zh-hans:软件;zh-hant:軟體;}-软件 文章"
    applied = "-{A|zh-hans:软件;zh-hant:軟體;}-软件"
    assert convert_markup(hidden, "zh-hant") == "軟體 文章"
    assert convert_markup(applied, "zh-hant") == "軟體"
    spaced = "-{ H|zh-hans:软件;zh-hant:軟體; }-软件"
    assert convert_markup(spaced, "zh-hant") == "軟體"
    for markup in (hidden, applied):
        rendered = convert_markup(markup, "zh-hant")
        assert "-{" not in rendered
        assert "zh-hans" not in rendered


def test_rule_precedence_is_document_order():
    """The first definition for a source term wins over later conflicts."""
    markup = "-{H|zh-hans:软件;zh-hant:軟體;}-" + "-{H|zh-hans:软件;zh-hant:电脑;}-" + "软件"
    assert convert_markup(markup, "zh-hant") == "軟體"


def test_rule_cycles_terminate_and_are_idempotent():
    """Conflicting two-way rules stop and a second pass is a no-op."""
    markup = "-{H|zh-hans:甲;zh-hant:乙;}-" + "-{H|zh-hans:乙;zh-hant:甲;}-甲"
    once = convert_markup(markup, "zh-hant")
    assert once in {"甲", "乙"}
    assert convert_markup(once, "zh-hant") == once


def test_rules_apply_to_selection_bodies():
    """Page rules also rewrite the chosen body of a selection block."""
    markup = "-{H|zh-hans:甲;zh-hant:乙;}-" + "-{zh-hans:甲;zh-hant:甲}-"
    assert convert_markup(markup, "zh-hant") == "乙"


def test_title_and_unknown_flags_degrade_safely():
    """``T`` is title metadata and unknown flags keep the original block."""
    assert convert_markup("-{T|zh-hans:标题;zh-hant:標題;}-正文", "zh-hant") == "正文"
    assert convert_markup("-{X|软件}-", "zh-hant") == "-{X|软件}-"


def test_malformed_markup_is_preserved_and_never_raises():
    """An unclosed block is returned literally instead of raising."""
    assert convert_markup("-{软件", "zh-hant") == "-{软件"
    assert convert_markup("-{H|zh-hans:软件", "zh-hant") == "-{H|zh-hans:软件"


def test_link_targets_and_namespaces_are_not_rewritten():
    """Captions convert, but wiki-link targets and category/file targets do not."""
    assert convert_markup("[[软件]]", "zh-tw") == "[[软件|軟體]]"
    assert convert_markup("[[软件|软件]]", "zh-tw") == "[[软件|軟體]]"
    assert convert_markup("[[软件#历史]]", "zh-tw") == "[[软件#历史|軟體]]"
    assert convert_markup("[[Category:软件]]", "zh-tw") == "[[Category:软件]]"
    assert convert_markup("[[File:软件.png]]", "zh-tw") == "[[File:软件.png]]"
    assert convert_markup("[[File:软件.png|thumb|软件]]", "zh-tw") == "[[File:软件.png|thumb|軟體]]"


def test_external_and_markdown_destinations_are_not_rewritten():
    """Only link labels convert; URLs and Markdown destinations stay identical."""
    assert (
        convert_markup("[https://example.com/软件 软件]", "zh-tw")
        == "[https://example.com/软件 軟體]"
    )
    assert (
        convert_markup("[软件](https://example.com/软件)", "zh-tw")
        == "[軟體](https://example.com/软件)"
    )
    assert convert_markup("![软件](软件.png)", "zh-tw") == "![软件](软件.png)"
    assert convert_markup("https://example.com/软件", "zh-tw") == "https://example.com/软件"


def test_code_html_and_template_constructs_are_protected():
    """Inline/fenced code, nowiki and templates do not have their text converted."""
    markup = "`软件` <nowiki>软件</nowiki> <code>软件</code> {{模板|软件}}"
    assert "软件" in convert_markup(markup, "zh-tw")
    assert "軟體" not in convert_markup(markup, "zh-tw")
    fenced = "```\n软件\n```"
    assert convert_markup(fenced, "zh-tw") == fenced


def test_convert_markup_is_idempotent():
    """Rules and conversions settle after one pass."""
    markup = "-{H|zh-hans:软件;zh-hant:軟體;}-软件 [[软件|软件]] [软件](x/软件)"
    once = convert_markup(markup, "zh-tw")
    assert convert_markup(once, "zh-tw") == once


def test_convert_html_only_touches_text_nodes():
    """Tags and attributes are byte-for-byte identical to the input."""
    source = (
        '<p>软件</p><a href="/wiki/软件" title="软件">软件</a>'
        '<img src="软件.png" alt="软件">'
        '<input value="软件" placeholder="软件">'
    )
    assert convert_html(source, "zh-tw") == (
        '<p>軟體</p><a href="/wiki/软件" title="软件">軟體</a>'
        '<img src="软件.png" alt="软件">'
        '<input value="软件" placeholder="软件">'
    )


@pytest.mark.parametrize(
    "tag",
    ["script", "style", "pre", "code", "kbd", "samp", "textarea"],
)
def test_convert_html_skips_protected_elements(tag):
    """Protected element bodies and their tags are returned unchanged."""
    source = f"<{tag}>软件</{tag}>正文"
    assert convert_html(source, "zh-tw") == f"<{tag}>软件</{tag}>正文"


def test_convert_html_honors_translate_and_class_markers():
    """``translate="no"`` and ``no-convert`` suppress conversion for descendants."""
    source = (
        '<span translate="no">软件</span>'
        '<span class="x no-convert">软件</span>'
        '<span class="no-convert"><b>软件</b></span>'
    )
    assert convert_html(source, "zh-tw") == source


def test_convert_html_preserves_entities_whitespace_and_offers_idempotence():
    """Entities and whitespace survive; a second pass is a no-op."""
    source = "<p>&amp; 软件 &lt; &nbsp; \n</p>"
    once = convert_html(source, "zh-tw")
    assert once == "<p>&amp; 軟體 &lt; &nbsp; \n</p>"
    assert convert_html(once, "zh-tw") == once


def test_convert_html_is_a_no_op_for_non_chinese():
    """English and other configured languages leave HTML untouched."""
    assert convert_html("<p>软件</p>", "en") == "<p>软件</p>"


def test_variant_for_request_prefers_session_then_cookie(settings):
    """The signed-in preference wins over the cookie, matching LocaleMiddleware."""
    request = SimpleNamespace(
        session={"_language": "zh-tw"},
        COOKIES={settings.LANGUAGE_COOKIE_NAME: "zh-hk"},
    )
    assert variant_for_request(request) == "zh-tw"

    request = SimpleNamespace(session={}, COOKIES={settings.LANGUAGE_COOKIE_NAME: "zh-hk"})
    assert variant_for_request(request) == "zh-hk"

    request = SimpleNamespace(session={"_language": ""}, COOKIES={})
    with translation.override("zh-hant"):
        assert variant_for_request(request) == "zh-hant"
    with translation.override("en"):
        assert variant_for_request(SimpleNamespace(session={}, COOKIES={})) is None


def test_variant_for_request_uses_middleware_cache():
    """A recorded regional variant is returned even after catalogue activation."""
    request = SimpleNamespace(zh_variant="zh-mo", session={}, COOKIES={})
    assert variant_for_request(request) == "zh-mo"


def test_labels_and_footer_options():
    """Every advertised option has a native label and a selected marker."""
    labels = {option["code"]: option["label"] for option in language_options("zh-tw")}
    assert labels["en"] == "English"
    assert labels["zh-hans"] == "简体中文"
    assert labels["zh-hant"] == "繁體中文"
    assert labels["zh-cn"] == "大陆简体"
    assert labels["zh-sg"] == "新加坡简体"
    assert labels["zh-my"] == "马来西亚简体"
    assert labels["zh-tw"] == "台灣正體"
    assert labels["zh-hk"] == "香港繁體"
    assert labels["zh-mo"] == "澳門繁體"
    selected = {option["code"] for option in language_options("zh-tw") if option["selected"]}
    assert selected == {"zh-tw"}
    assert {option["code"] for option in language_options("en-us") if option["selected"]} == {"en"}
    assert variant_label("zh-tw") == "台灣正體"
    assert variant_label("en") == ""
