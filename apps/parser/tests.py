"""Tests for the wikitext engine, the parser boundary and the v1 contract."""

import json
import threading
import urllib.request
from collections.abc import Mapping, Set
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from apps.core.exceptions import ParserServiceError
from apps.core.services.parser import (
    ParsedMarkdown,
    ParsedWikitext,
    parse_cache,
    parse_markdown_facts,
    parser_is_configured,
    parse_wikitext,
    register_wikitext_parser,
    render_wikitext,
)
from apps.parser.conformance import (
    CONTRACT_VERSION,
    assert_markdown_conformance,
    assert_parser_conformance,
    assert_renderer_conformance,
    check_markdown_conformance,
    check_parser_conformance,
    check_renderer_conformance,
    load_conformance_cases,
    load_markdown_fact_cases,
    load_render_cases,
)
from apps.parser.apps import create_parser
from apps.parser.engine import RegexWikitextParser
from apps.parser.remote import RemoteWikitextParser
from common.utils import internal_urlopen


def test_redirect_extraction_variants():
    """English, Chinese, colon and case variants all resolve to a target."""
    parser = RegexWikitextParser()
    assert parser.parse("#REDIRECT [[Foo]]").redirect_target == "Foo"
    assert parser.parse("#redirect [[Foo]]").redirect_target == "Foo"
    assert parser.parse("#重定向 [[Foo]]").redirect_target == "Foo"
    assert parser.parse("#REDIRECT: [[Foo]]").redirect_target == "Foo"
    assert parser.parse("  #redirect [[Foo Bar]]").redirect_target == "Foo Bar"


def test_redirect_requires_first_line():
    """A directive that is not at the top of the document is plain text."""
    parser = RegexWikitextParser()
    assert parser.parse("Intro\n#REDIRECT [[Foo]]").redirect_target is None


def test_link_extraction():
    """Links lose their captions and surrounding spaces; empty targets are dropped."""
    parser = RegexWikitextParser()
    parsed = parser.parse("See [[Foo]] and [[Bar|the bar]] then [[ Baz ]]")
    assert parsed.link_targets == ["Foo", "Bar", "Baz"]


def test_normal_page_has_no_redirect():
    """Regular content parses without a redirect target."""
    parser = RegexWikitextParser()
    parsed = parser.parse("Hello [[World]]")
    assert parsed.redirect_target is None
    assert parsed.link_targets == ["World"]


def test_wikitext_external_links_are_absolute_http_only():
    """Only bracket-delimited http(s) URLs are external links."""
    parsed = parse_wikitext("See [https://example.com Example] and [ftp://x y]")
    assert parsed.external_links == ["https://example.com"]


def test_external_link_scan_tolerates_malformed_urls():
    """A malformed URL is ignored instead of raising."""
    parsed = parse_wikitext("[https://[ broken] text")
    assert parsed.external_links == []


def test_parse_cache_reuses_results_within_one_scope():
    """Projection syncs share one parse per document without leaking across scopes."""
    with parse_cache():
        first = parse_wikitext("[[Cached Target]]")
        second = parse_wikitext("[[Cached Target]]")
    assert first is second
    assert parse_wikitext("[[Cached Target]]") is not parse_wikitext("[[Cached Target]]")


def test_markdown_facts_extract_wikilinks_transclusions_and_external_links():
    """Markdown facts cover native links, templates and absolute URLs."""
    facts = parse_markdown_facts("See [[Foo|label]], {{Bar}} and [site](https://example.com).")
    assert facts.link_targets == ["Foo"]
    assert facts.template_targets == ["Bar"]
    assert facts.external_links == ["https://example.com"]


def test_markdown_facts_skip_images_relative_links_fragments_and_mailto():
    """Images, relative links, fragments and mailto are not external links."""
    facts = parse_markdown_facts(
        "![alt](https://img.example/x.png) [rel](/wiki/Foo) [frag](#here) "
        "[mail](mailto:a@b) <https://auto.example>"
    )
    assert facts.external_links == ["https://auto.example"]


def test_template_target_extraction():
    """Template names are extracted without their parameters."""
    parsed = RegexWikitextParser().parse("{{Greeting|name=World}} and {{:Shared}}")
    assert parsed.template_targets == ["Greeting", ":Shared"]
    assert RegexWikitextParser().parse("{{{name|World}}}").template_targets == []


def test_nested_template_targets_are_extracted_without_parameter_names():
    """Nested calls inside arguments are indexed, while parameters are not."""
    parsed = RegexWikitextParser().parse(
        "{{Wrapper|{{Greeting|{{{name|World}}}}}}} and {{{fallback|{{Default}}}}}"
    )
    assert parsed.template_targets == ["Wrapper", "Greeting", "Default"]


def test_parser_handles_large_malformed_documents_linearly():
    """Unclosed category links and long equals runs do not backtrack."""
    engine = RegexWikitextParser()
    hostile = "[[Category:" + "x" * 100_000
    assert engine.parse(hostile).categories == []

    long_equals = "=" * 5_000 + "heading"
    assert engine.parse(long_equals).sections == []


def test_section_headings_and_categories_are_extracted():
    """Headings keep their text; category links drop the prefix and caption."""
    parsed = RegexWikitextParser().parse(
        "== History ==\nText\n=== Deep ===\n[[Category:Science]] [[Category:History|h]]"
    )
    assert parsed.sections == ["History", "Deep"]
    assert parsed.categories == ["Science", "History"]


def test_boundary_dispatches_to_registered_parser():
    """core's parse_wikitext dispatches to the parser app implementation."""
    assert parser_is_configured()
    parsed = parse_wikitext("#REDIRECT [[Boundary Page]]")
    assert parsed.redirect_target == "Boundary Page"


class ContractFixtureParser:
    """A stub replacement that replays the checked-in contract responses.

    It implements no parsing at all: it proves that the contract is expressed by
    the fixture and the protocol, not by the regex engine's internals.
    """

    def __init__(self) -> None:
        self._responses = {case.wikitext: case.expected for case in load_conformance_cases()}

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Return the fixture response, or an empty result for unknown input."""
        return self._responses.get(wikitext, ParsedWikitext())

    def parse_markdown(self, markdown: str) -> ParsedMarkdown:
        """Return no facts; this stub only proves the wikitext parse contract."""
        return ParsedMarkdown()

    def render_html(
        self,
        wikitext: str,
        *,
        link_prefix: str = "/wiki/",
        image_map=None,
        interwiki_map=None,
        existing_titles=None,
        thumbnail_map=None,
        media_map=None,
    ) -> str:
        """Return no HTML; this stub only proves the parse contract."""
        return ""

    def render_markdown(
        self,
        text: str,
        *,
        link_prefix: str = "/wiki/",
        image_map=None,
        interwiki_map=None,
        existing_titles=None,
        thumbnail_map=None,
        media_map=None,
    ) -> str:
        """Return no HTML; this stub only proves the parse contract."""
        return ""


class BrokenParser:
    """An implementation that satisfies the protocol but not the contract."""

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Return an empty result regardless of the input."""
        return ParsedWikitext()


class ExplodingParser:
    """An implementation that raises instead of returning a result."""

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Fail on every input."""
        raise RuntimeError("boom")


def test_contract_cases_are_versioned_and_named_uniquely():
    """The checked-in fixture declares the expected contract version and unique cases."""
    cases = load_conformance_cases()
    assert CONTRACT_VERSION == 1
    assert len(cases) >= 10
    names = [case.name for case in cases]
    assert len(names) == len(set(names))
    assert all(case.wikitext is not None for case in cases)


def test_regex_engine_passes_the_v1_conformance_suite():
    """The in-process engine is the reference implementation of contract v1."""
    assert check_parser_conformance(RegexWikitextParser()) == []
    assert_parser_conformance(RegexWikitextParser())


def test_contract_is_engine_neutral_and_dispatchable():
    """A different implementation can be registered behind the same boundary and pass."""
    original = RegexWikitextParser()
    try:
        register_wikitext_parser(ContractFixtureParser())
        assert parse_wikitext("#REDIRECT [[Foo]]").redirect_target == "Foo"
        assert check_parser_conformance(ContractFixtureParser()) == []
    finally:
        register_wikitext_parser(original)


def test_conformance_suite_rejects_a_nonconforming_parser():
    """The suite is not vacuous: a protocol-compliant but wrong parser fails."""
    failures = check_parser_conformance(BrokenParser())
    assert failures
    with pytest.raises(AssertionError, match="parser conformance failures"):
        assert_parser_conformance(BrokenParser())


def test_conformance_suite_reports_exceptions_without_aborting():
    """A raising implementation is reported, and later cases still run."""
    failures = check_parser_conformance(ExplodingParser())
    assert len(failures) == len(load_conformance_cases())
    assert all("RuntimeError: boom" in failure for failure in failures)


class BrokenMarkdownParser:
    """A Markdown fact implementation that returns nothing."""

    def parse_markdown(self, markdown: str) -> ParsedMarkdown:
        """Return an empty result regardless of the input."""
        return ParsedMarkdown()


def test_markdown_cases_are_versioned_and_named_uniquely():
    """The checked-in Markdown fact fixture declares a version and unique cases."""
    cases = load_markdown_fact_cases()
    assert len(cases) >= 5
    names = [case.name for case in cases]
    assert len(names) == len(set(names))


def test_markdown_engine_passes_the_v1_conformance_suite():
    """The in-process engine is the reference Markdown fact implementation."""
    assert check_markdown_conformance(RegexWikitextParser()) == []
    assert_markdown_conformance(RegexWikitextParser())


def test_markdown_conformance_suite_rejects_a_nonconforming_parser():
    """The Markdown suite is not vacuous: an empty implementation fails."""
    assert check_markdown_conformance(BrokenMarkdownParser())
    with pytest.raises(AssertionError, match="markdown conformance failures"):
        assert_markdown_conformance(BrokenMarkdownParser())


class FixtureRenderer:
    """A stub renderer that replays the checked-in rendering responses."""

    def __init__(self) -> None:
        self._responses = {
            self._key(case.wikitext, case.images, case.existing_titles): case.html
            for case in load_render_cases()
        }

    @staticmethod
    def _key(
        wikitext: str,
        images: Mapping[str, str] | None,
        existing_titles: tuple[str, ...] | None,
    ) -> tuple[str, tuple[tuple[str, str], ...], tuple[str, ...] | None]:
        return (
            wikitext,
            tuple(sorted((images or {}).items())),
            None if existing_titles is None else tuple(sorted(existing_titles)),
        )

    def __call__(
        self,
        wikitext: str,
        *,
        image_map: Mapping[str, str] | None = None,
        existing_titles: Set[str] | None = None,
    ) -> str:
        """Return the fixture HTML, or an empty document for unknown input."""
        key = self._key(
            wikitext,
            image_map,
            None if existing_titles is None else tuple(existing_titles),
        )
        return self._responses.get(key, "")


def test_render_cases_are_versioned_and_named_uniquely():
    """The checked-in rendering fixture declares the expected version and unique cases."""
    cases = load_render_cases()
    names = [case.name for case in cases]
    assert len(cases) >= 10
    assert len(names) == len(set(names))


def test_regex_engine_passes_the_v1_render_contract():
    """The in-process renderer is the reference implementation of render v1."""
    engine = RegexWikitextParser()

    def renderer(text: str, **options) -> str:
        return engine.render_html(text, **options)

    assert check_renderer_conformance(renderer) == []
    assert_renderer_conformance(renderer)


def test_render_contract_is_engine_neutral():
    """A different renderer can pass the same rendering contract."""
    assert check_renderer_conformance(FixtureRenderer()) == []


def test_render_suite_rejects_a_nonconforming_renderer():
    """The rendering suite is not vacuous: an empty renderer fails."""
    failures = check_renderer_conformance(lambda text: "")
    assert failures
    with pytest.raises(AssertionError, match="renderer conformance failures"):
        assert_renderer_conformance(lambda text: "")


def test_render_contract_escapes_raw_html():
    """The renderer never emits source HTML: it always escapes it."""
    engine = RegexWikitextParser()
    rendered = engine.render_html("== <script> ==")
    assert rendered == '<h2 id="section">&lt;script&gt;</h2>'
    assert engine.render_html("[[Foo|<img src=x onerror=alert(1)>]]") == (
        '<p><a href="/wiki/Foo">&lt;img src=x onerror=alert(1)&gt;</a></p>'
    )


def test_render_verbatim_elements_and_rules():
    """nowiki/pre/code/br/hr and sup/sub render escaped, unparsed content."""
    engine = RegexWikitextParser()
    assert engine.render_html("<nowiki>[[Foo]] & <b>x</b></nowiki>") == (
        "<p>[[Foo]] &amp; &lt;b&gt;x&lt;/b&gt;</p>"
    )
    assert engine.render_html("<pre>a & b\n  keep</pre>") == "<pre>a &amp; b\n  keep</pre>"
    assert engine.render_html("Use <code>[[Foo]] < y</code> here") == (
        "<p>Use <code>[[Foo]] &lt; y</code> here</p>"
    )
    assert engine.render_html("a<br>b") == "<p>a<br>b</p>"
    assert engine.render_html("before\n----\nafter") == "<p>before</p>\n<hr>\n<p>after</p>"
    assert engine.render_html("H<sub>2</sub>O x<sup>'''2'''</sup>") == (
        "<p>H<sub>2</sub>O x<sup><strong>2</strong></sup></p>"
    )
    assert "references" not in engine.render_html("<nowiki><ref>x</ref></nowiki>")


def test_render_heading_ids_and_table_of_contents():
    """Headings get unique slugged ids and __TOC__ lists every heading."""
    engine = RegexWikitextParser()
    assert engine.render_html("== [[Foo|Bar]] ==\n== A B ==") == (
        '<h2 id="Bar"><a href="/wiki/Foo">Bar</a></h2>\n<h2 id="A_B">A B</h2>'
    )
    assert engine.render_html("== History ==\n== History ==") == (
        '<h2 id="History">History</h2>\n<h2 id="History_2">History</h2>'
    )
    assert engine.render_html("__TOC__\n== A ==\n== A ==") == (
        '<div class="toc"><ul><li><a href="#A">A</a></li>'
        '<li><a href="#A_2">A</a></li></ul></div>\n'
        '<h2 id="A">A</h2>\n<h2 id="A_2">A</h2>'
    )
    from apps.parser.render import table_of_contents

    assert table_of_contents("== A ==\n=== B ===") == (
        '<div class="toc"><ul><li><a href="#A">A</a></li>' '<li><a href="#B">B</a></li></ul></div>'
    )


def test_render_red_links_with_existing_titles():
    """A supplied existing-title set marks missing internal links with class new."""
    engine = RegexWikitextParser()
    html = engine.render_html(
        "[[Existing Page]] [[Missing Page]]",
        existing_titles={"existing page"},
    )
    assert html == (
        '<p><a href="/wiki/Existing_Page">Existing Page</a> '
        '<a class="new" href="/wiki/Missing_Page">Missing Page</a></p>'
    )
    assert 'class="new"' not in engine.render_html("[[Missing Page]]")


@pytest.mark.django_db
def test_existing_render_titles_resolves_active_pages():
    """The web helper returns renderer keys for links whose page exists."""
    from tests.factories import make_page

    make_page(title="Existing Page")

    from apps.core.services.links import existing_render_titles

    assert existing_render_titles("[[Existing Page]] [[Missing Page]] [[Category:Science]]") == {
        "existing page"
    }


def test_render_table_extended_attributes():
    """Tables and cells keep class, id, style, colspan, rowspan and scope."""
    engine = RegexWikitextParser()
    html = engine.render_html(
        '{| class="wikitable" style="width:100%"\n|-\n'
        '| class="a" id="b" style="color:red" colspan="2" rowspan="3" scope="col" | X\n|}'
    )
    assert html == (
        '<table class="wikitable" style="width:100%"><tr>'
        '<td class="a" id="b" style="color:red" colspan="2" rowspan="3" scope="col">X</td>'
        "</tr></table>"
    )
    assert 'scope="bad"' not in engine.render_html('{|\n|-\n| scope="bad" | X\n|}')


def test_render_image_options():
    """frame/frameless/upright/alignment and NNxNNpx sizing are honored."""
    engine = RegexWikitextParser()
    images = {"Photo.jpg": "/api/v1/files/1/"}
    assert engine.render_html(
        "[[File:Photo.jpg|thumb|upright|left|200x150px|A caption]]", image_map=images
    ) == (
        '<p><figure><img src="/api/v1/files/1/" alt="A caption" '
        'class="mw-align-left mw-upright" width="200" height="150">'
        "<figcaption>A caption</figcaption></figure></p>"
    )
    assert engine.render_html("[[File:Photo.jpg|frame|300px|Framed]]", image_map=images) == (
        '<p><figure><img src="/api/v1/files/1/" alt="Framed">'
        "<figcaption>Framed</figcaption></figure></p>"
    )
    assert engine.render_html("[[File:Photo.jpg|frameless|right|Cap]]", image_map=images) == (
        '<p><figure><img src="/api/v1/files/1/" alt="Cap" class="mw-align-right">'
        "<figcaption>Cap</figcaption></figure></p>"
    )


def test_render_gallery_uses_image_map():
    """A gallery lists mapped images with captions and keeps unmapped text."""
    engine = RegexWikitextParser()
    html = engine.render_html(
        "<gallery>\nPhoto.jpg|A caption\nMissing.jpg|Nope\n</gallery>",
        image_map={"Photo.jpg": "/api/v1/files/1/"},
    )
    assert html == (
        '<ul class="gallery"><li><img src="/api/v1/files/1/" alt="A caption">'
        '<span class="gallery-caption">A caption</span></li>'
        "<li>Missing.jpg|Nope</li></ul>"
    )


def test_render_image_parameters_and_thumbnails():
    """Mapped images honour thumb/width/caption parameters."""
    engine = RegexWikitextParser()
    images = {"Photo.jpg": "/api/v1/files/1/"}
    assert engine.render_html("[[File:Photo.jpg|thumb|200px|A caption]]", image_map=images) == (
        '<p><figure><img src="/api/v1/files/1/" alt="A caption" width="200">'
        "<figcaption>A caption</figcaption></figure></p>"
    )
    assert engine.render_html("[[File:Photo.jpg|200px]]", image_map=images) == (
        '<p><img src="/api/v1/files/1/" alt="Photo.jpg" width="200"></p>'
    )


def test_render_citations_with_explicit_references_marker():
    """A reference renders a numbered sup and the marker renders the list."""
    engine = RegexWikitextParser()
    assert engine.render_html("Text<ref>Source</ref>.\n\n<references/>") == (
        '<p>Text<sup class="reference"><a href="#cite_note-1">[1]</a></sup>.</p>\n'
        '<ol class="references"><li id="cite_note-1">'
        '<span class="reference-text">Source</span></li></ol>'
    )


def test_render_citations_without_marker_append_a_references_section():
    """Without a marker the renderer appends the documented heading and list."""
    engine = RegexWikitextParser()
    assert engine.render_html("Text<ref>Source</ref>") == (
        '<p>Text<sup class="reference"><a href="#cite_note-1">[1]</a></sup></p>\n'
        "<h2>References</h2>\n"
        '<ol class="references"><li id="cite_note-1">'
        '<span class="reference-text">Source</span></li></ol>'
    )


def test_render_named_references_are_reused_and_duplicates_keep_the_first():
    """Named reuses share one number; a duplicate definition keeps the first text."""
    engine = RegexWikitextParser()
    html = engine.render_html(
        'A<ref name="x">One</ref> B<ref name="x" /> C<ref name="x">Two</ref>\n\n<references/>'
    )
    assert html.count('href="#cite_note-1"') == 3
    assert "[1]</a></sup>" in html
    assert html.count("<li id=") == 1
    assert '<span class="reference-text">One</span>' in html
    assert "Two" not in html


def test_render_undefined_named_reference_is_deterministic():
    """A self-closing missing name still gets a numbered empty footnote."""
    engine = RegexWikitextParser()
    assert engine.render_html('A<ref name="missing" />\n\n<references/>') == (
        '<p>A<sup class="reference"><a href="#cite_note-1">[1]</a></sup></p>\n'
        '<ol class="references"><li id="cite_note-1">'
        '<span class="reference-text"></span></li></ol>'
    )


def test_render_reference_content_is_rendered_and_escaped():
    """Footnote text supports inline markup and never passes raw HTML through."""
    engine = RegexWikitextParser()
    html = engine.render_html("<ref>See [[Foo|the foo]] <b>x</b>.</ref>\n\n<references/>")
    assert '<a href="/wiki/Foo">the foo</a>' in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html
    assert "<b>" not in html


def test_render_syntaxhighlight_escapes_code_and_keeps_language():
    """Highlighted code is escaped and its language becomes a class."""
    engine = RegexWikitextParser()
    assert engine.render_html('<syntaxhighlight lang="python">if a < b:</syntaxhighlight>') == (
        '<pre class="mw-highlight"><code class="language-python">' "if a &lt; b:</code></pre>"
    )
    assert engine.render_html("<syntaxhighlight>x & y</syntaxhighlight>") == (
        '<pre class="mw-highlight"><code>x &amp; y</code></pre>'
    )


def test_render_source_alias_and_unsafe_language():
    """``source`` is an alias; an unsafe language name never reaches the class."""
    engine = RegexWikitextParser()
    assert engine.render_html('<source lang="rust">let x = 1;</source>') == (
        '<pre class="mw-highlight"><code class="language-rust">let x = 1;</code></pre>'
    )
    assert engine.render_html('<syntaxhighlight lang="a b">x</syntaxhighlight>') == (
        '<pre class="mw-highlight"><code>x</code></pre>'
    )


def test_syntaxhighlight_code_is_not_scanned_for_references():
    """Ref-like text inside a highlighted block is code, not a citation."""
    engine = RegexWikitextParser()
    html = engine.render_html("<syntaxhighlight><ref>x</ref></syntaxhighlight>")
    assert html == ('<pre class="mw-highlight"><code>&lt;ref&gt;x&lt;/ref&gt;</code></pre>')
    assert "references" not in html


def test_boundary_renders_through_registered_parser():
    """core's render_wikitext dispatches to the parser app implementation."""
    assert render_wikitext("== Heading ==") == '<h2 id="Heading">Heading</h2>'
    assert render_wikitext("[[Foo]]", link_prefix="/p/") == '<p><a href="/p/Foo">Foo</a></p>'
    assert (
        render_wikitext("[[File:Photo.jpg]]", image_map={"Photo.jpg": "/api/v1/files/1/"})
        == '<p><img src="/api/v1/files/1/" alt="Photo.jpg"></p>'
    )


def test_renderer_resolves_interwiki_links_and_falls_back():
    """Registered prefixes become external links; unknown prefixes stay internal."""
    interwiki = {"w": "https://en.wikipedia.org/wiki/$1"}
    assert render_wikitext("[[w:Main Page|Wikipedia]]", interwiki_map=interwiki) == (
        '<p><a class="external" rel="nofollow" '
        'href="https://en.wikipedia.org/wiki/Main_Page">Wikipedia</a></p>'
    )
    assert render_wikitext("[[W:Main Page]]", interwiki_map=interwiki) == (
        '<p><a class="external" rel="nofollow" '
        'href="https://en.wikipedia.org/wiki/Main_Page">W:Main Page</a></p>'
    )
    assert render_wikitext("[[w:A&B#Section|A and B]]", interwiki_map=interwiki) == (
        '<p><a class="external" rel="nofollow" '
        'href="https://en.wikipedia.org/wiki/A%26B#Section">A and B</a></p>'
    )
    assert render_wikitext("[[unknown:Foo]]", interwiki_map=interwiki) == (
        '<p><a href="/wiki/unknown%3AFoo">unknown:Foo</a></p>'
    )
    assert "external" not in render_wikitext("[[w:]]", interwiki_map=interwiki)
    assert "external" not in render_wikitext("[[:w:Foo]]", interwiki_map=interwiki)
    assert render_wikitext("[[Category:Science]]", interwiki_map=interwiki) == ""


@pytest.fixture
def parser_service():
    """Run a stub parse-v1 HTTP service and expose its URL and captured state."""
    state: dict[str, object] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server API
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            state["token"] = self.headers.get("X-Djanki-Internal-Token")
            state["path"] = self.path
            state["wikitext"] = body.get("wikitext")
            state["body"] = body
            if state.get("fail"):
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.endswith("/parse-markdown"):
                payload = json.dumps(
                    {
                        "link_targets": ["Foo"],
                        "template_targets": ["Bar"],
                        "external_links": ["https://e.com"],
                        "images": [],
                    }
                ).encode()
                contract = "markdown-parser/1"
            elif self.path.endswith("/render-markdown"):
                payload = json.dumps({"html": "<h1>Title</h1>\n"}).encode()
                contract = "markdown-renderer/1"
            elif self.path.endswith("/render"):
                payload = json.dumps({"html": "<h2>Heading</h2>"}).encode()
                contract = "wikitext-renderer/1"
            else:
                payload = json.dumps(
                    {
                        "redirect_target": None,
                        "link_targets": ["Foo"],
                        "template_targets": [],
                        "sections": [],
                        "categories": [],
                        "images": [],
                        "external_links": [],
                    }
                ).encode()
                contract = "wikitext-parser/1"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header(
                "X-Djanki-Contract", "wrong/9" if state.get("bad_contract") else contract
            )
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()


def test_remote_parser_uses_the_service_and_token(parser_service):
    """Facts come from the service; rendering stays local."""
    url, state = parser_service
    parser = RemoteWikitextParser(url, token="secret")

    parsed = parser.parse("See [[Foo]]")

    assert parsed.link_targets == ["Foo"]
    assert state["token"] == "secret"
    assert state["wikitext"] == "See [[Foo]]"
    assert state["path"] == "/internal/v1/parse"
    assert (
        parser.render_html("== Heading ==", image_map={"Photo.jpg": "/api/v1/files/1/"})
        == "<h2>Heading</h2>"
    )
    assert state["path"] == "/internal/v1/render"
    assert state["body"]["images"] == {"Photo.jpg": "/api/v1/files/1/"}
    assert "thumbnails" not in state["body"]
    thumbnails = {"Photo.jpg": {"200": "/api/v1/files/1/thumb/200/"}}
    media = {"Song.mp3": "audio/mpeg"}
    parser.render_html("[[File:Photo.jpg|200px]]", thumbnail_map=thumbnails, media_map=media)
    assert state["body"]["thumbnails"] == thumbnails
    assert state["body"]["media"] == media
    assert parser.render_markdown("# Title") == "<h1>Title</h1>\n"
    assert state["path"] == "/internal/v1/render-markdown"
    parser.render_markdown(
        "[[Missing]] [[File:Photo.jpg|200px]] [[File:Song.mp3]]",
        interwiki_map={"w": "https://en.wikipedia.org/wiki/$1"},
        existing_titles=set(),
        thumbnail_map=thumbnails,
        media_map=media,
    )
    assert state["body"]["interwiki"] == {"w": "https://en.wikipedia.org/wiki/$1"}
    assert state["body"]["existing_titles"] == []
    assert state["body"]["thumbnails"] == thumbnails
    assert state["body"]["media"] == media
    facts = parser.parse_markdown("[[Foo]] {{Bar}} [x](https://e.com)")
    assert facts.link_targets == ["Foo"]
    assert facts.template_targets == ["Bar"]
    assert facts.external_links == ["https://e.com"]
    assert state["path"] == "/internal/v1/parse-markdown"


def test_internal_service_calls_ignore_configured_http_proxies(monkeypatch, parser_service):
    """Internal calls must not send their token through an ambient HTTP proxy."""
    url, _ = parser_service
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:9"})
    monkeypatch.setattr(urllib.request, "_opener", None)

    http_request = urllib.request.Request(
        f"{url}/internal/v1/parse",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with internal_urlopen(http_request, timeout=2.0) as response:
        assert response.status == 200


def test_remote_parser_reports_http_failures(parser_service):
    """A non-200 service response becomes a domain parser error."""
    url, state = parser_service
    state["fail"] = True

    with pytest.raises(ParserServiceError, match="HTTP 500"):
        RemoteWikitextParser(url).parse("Text")


def test_remote_parser_rejects_a_contract_mismatch(parser_service):
    """A different contract version is rejected instead of trusted."""
    url, state = parser_service
    state["bad_contract"] = True

    with pytest.raises(ParserServiceError, match="contract"):
        RemoteWikitextParser(url).parse("Text")
    with pytest.raises(ParserServiceError, match="contract"):
        RemoteWikitextParser(url).render_html("Text")


def test_create_parser_selects_service_or_fallback():
    """The URL setting switches between the Rust client and the local engine."""
    assert isinstance(create_parser("http://parser.internal"), RemoteWikitextParser)
    assert isinstance(create_parser(""), RegexWikitextParser)


class MarkdownFixtureRenderer:
    """A stub Markdown renderer that replays the checked-in responses."""

    def __init__(self) -> None:
        from apps.parser.conformance import load_markdown_cases

        self._responses = {case.markdown: case.html for case in load_markdown_cases()}

    def __call__(self, markdown: str) -> str:
        """Return the fixture HTML, or an empty document for unknown input."""
        return self._responses.get(markdown, "")


def test_markdown_reference_passes_the_v1_contract():
    """The Markdown renderer is the reference implementation of markdown-v1."""
    from apps.parser.conformance import (
        assert_markdown_render_conformance,
        check_markdown_render_conformance,
    )
    from apps.parser.markdown import render_markdown

    assert check_markdown_render_conformance(render_markdown) == []
    assert_markdown_render_conformance(render_markdown)


def test_markdown_contract_is_engine_neutral():
    """A fixture replay passes the same contract."""
    from apps.parser.conformance import check_markdown_render_conformance

    assert check_markdown_render_conformance(MarkdownFixtureRenderer()) == []


def test_markdown_suite_rejects_a_nonconforming_renderer():
    """The Markdown suite is not vacuous."""
    from apps.parser.conformance import assert_markdown_render_conformance

    with pytest.raises(AssertionError, match="markdown conformance failures"):
        assert_markdown_render_conformance(lambda text: "")


def test_markdown_code_spans_keep_wiki_links_literal():
    """Inline code is not transformed into wiki links or emphasis."""
    from apps.parser.markdown import render_markdown

    assert render_markdown("`[[Foo]]`") == "<p><code>[[Foo]]</code></p>\n"
    assert render_markdown("`**中文**`") == "<p><code>**中文**</code></p>\n"


def test_markdown_fences_keep_wiki_links_and_cjk_emphasis_literal():
    """Fenced code blocks are not preprocessed."""
    from apps.parser.markdown import render_markdown

    text = "```\n[[Foo]]\n**中文**\n```"
    assert render_markdown(text) == "<pre><code>[[Foo]]\n**中文**\n</code></pre>\n"


def test_markdown_emphasis_next_to_cjk_and_punctuation():
    """CJK text can use emphasis without inserting spaces."""
    from apps.parser.markdown import render_markdown

    assert render_markdown("这是**粗体**文字") == "<p>这是<strong>粗体</strong>文字</p>\n"
    assert render_markdown("**中文**，后面") == "<p><strong>中文</strong>，后面</p>\n"


def test_boundary_renders_markdown_through_registered_parser():
    """core's render_markdown_text dispatches to the parser implementation."""
    from apps.core.services.parser import render_markdown_text

    assert render_markdown_text("# Title") == "<h1>Title</h1>\n"


def test_markdown_fallback_keeps_unsafe_urls_out_of_attributes():
    """The Python fallback never emits javascript:/data: into href or src."""
    from apps.parser.markdown import render_markdown

    for source in (
        "[x](javascript:alert(1))",
        "![a](javascript:alert(1))",
        "![a](data:text/html,x)",
    ):
        html = render_markdown(source).lower()
        assert 'href="javascript:' not in html
        assert 'src="javascript:' not in html
        assert 'src="data:' not in html


def test_markdown_renders_gfm_tables():
    """Pipe tables render as tables, not literal paragraphs."""
    from apps.parser.markdown import render_markdown

    html = render_markdown("| 特性 | 值 |\n| --- | --- |\n| 槽 | main |\n")
    assert "<table>" in html
    assert "<th>特性</th>" in html
    assert "<td>main</td>" in html


def test_markdown_marks_missing_wiki_links_as_new():
    """existing_titles drives red links in Markdown like wikitext."""
    from apps.parser.markdown import render_markdown

    html = render_markdown("[[Main Page]] 与 [[尚未创建的页面]]", existing_titles={"main page"})
    assert '<a href="/wiki/Main_Page">Main Page</a>' in html
    assert 'class="new"' in html
    # Without the set, nothing is marked (renderer never queries the DB).
    assert 'class="new"' not in render_markdown("[[尚未创建的页面]]")
