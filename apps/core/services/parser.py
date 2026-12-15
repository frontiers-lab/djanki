"""The parser boundary: ``core`` depends only on the interfaces in this module.

The wikitext parser lives in ``apps.parser``. Core services (and future consumers
such as the web UI, search and the MediaWiki adapter) must not import from that app
directly — they call :func:`parse_wikitext`, which dispatches to the implementation
that ``apps.parser`` registers at startup. This keeps the parsing engine swappable
and lets core work in contexts where no parser is installed.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Set
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from django.utils.html import escape

from apps.core.constants import CODE_CONTENT_MODEL_LABELS
from apps.core.exceptions import ParserNotConfigured

PARSER_CONTRACT_NAME = "wikitext-parser"
"""Name of the versioned parser contract (``docs/contracts/parse-v1.md``)."""

PARSER_CONTRACT_VERSION = 1
"""Version of the parser contract. Bump it for breaking changes."""

RENDER_CONTRACT_NAME = "wikitext-renderer"
"""Name of the versioned HTML rendering contract (``docs/contracts/render-v1.md``)."""

RENDER_CONTRACT_VERSION = 1
"""Version of the HTML rendering contract. Bump it for breaking changes."""

MARKDOWN_CONTRACT_NAME = "markdown-renderer"
"""Name of the native Markdown rendering contract."""

MARKDOWN_CONTRACT_VERSION = 1
"""Version of the Markdown rendering contract. Bump it for breaking changes."""

MARKDOWN_PARSE_CONTRACT_NAME = "markdown-parser"
"""Name of the native Markdown fact-extraction contract."""

MARKDOWN_PARSE_CONTRACT_VERSION = 1
"""Version of the Markdown fact contract. Bump it for breaking changes."""


@dataclass
class ParsedWikitext:
    """The structured facts a parser extracts from one wikitext document."""

    redirect_target: str | None = None
    """Title inside the ``#REDIRECT`` link, or ``None`` for a normal page."""

    link_targets: list[str] = field(default_factory=list)
    """Raw targets of ``[[...]]`` links, without fragments or captions."""

    template_targets: list[str] = field(default_factory=list)
    """Raw targets of ``{{...}}`` transclusions, without parameters."""

    sections: list[str] = field(default_factory=list)
    """Heading texts in document order, without the surrounding ``=`` marks."""

    categories: list[str] = field(default_factory=list)
    """Category-link targets in document order, without the namespace prefix."""

    images: list[str] = field(default_factory=list)
    """File/Image link targets in document order, without the namespace prefix."""

    external_links: list[str] = field(default_factory=list)
    """Absolute http(s) URLs from ``[url label]`` syntax, in document order."""


@dataclass
class ParsedMarkdown:
    """The structured facts a parser extracts from one Markdown document."""

    link_targets: list[str] = field(default_factory=list)
    """Raw ``[[...]]`` targets in document order, captions removed."""

    template_targets: list[str] = field(default_factory=list)
    """Raw ``{{...}}`` transclusion names in document order, without parameters."""

    external_links: list[str] = field(default_factory=list)
    """Absolute http(s) URLs from inline links and autolinks, in document order."""

    images: list[str] = field(default_factory=list)
    """File/Image link targets in document order, without the namespace prefix."""


@runtime_checkable
class WikitextParser(Protocol):
    """The contract every parser implementation must satisfy."""

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Parse one wikitext document into structured facts."""
        ...

    def parse_markdown(self, markdown: str) -> ParsedMarkdown:
        """Parse one native Markdown document into structured facts."""
        ...

    def render_html(
        self,
        wikitext: str,
        *,
        link_prefix: str = "/wiki/",
        image_map: Mapping[str, str] | None = None,
        interwiki_map: Mapping[str, str] | None = None,
        existing_titles: Set[str] | None = None,
        thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
        media_map: Mapping[str, str] | None = None,
    ) -> str:
        """Render one wikitext document to escaped HTML."""
        ...

    def render_markdown(
        self,
        text: str,
        *,
        link_prefix: str = "/wiki/",
        image_map: Mapping[str, str] | None = None,
        interwiki_map: Mapping[str, str] | None = None,
        existing_titles: Set[str] | None = None,
        thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
        media_map: Mapping[str, str] | None = None,
    ) -> str:
        """Render one native Markdown document to escaped HTML."""
        ...


_IMPLEMENTATION: WikitextParser | None = None

_PARSE_CACHE: ContextVar[dict[tuple[str, str], object] | None] = ContextVar(
    "djanki_parse_cache", default=None
)


@contextmanager
def parse_cache() -> Iterator[None]:
    """Share parse results across projections inside one revision transaction."""
    token = _PARSE_CACHE.set({})
    try:
        yield
    finally:
        _PARSE_CACHE.reset(token)


def register_wikitext_parser(parser: WikitextParser) -> None:
    """Install the parser implementation (called by ``apps.parser`` at startup)."""
    global _IMPLEMENTATION
    _IMPLEMENTATION = parser


def parser_is_configured() -> bool:
    """Return whether a parser implementation is registered."""
    return _IMPLEMENTATION is not None


def parse_wikitext(wikitext: str) -> ParsedWikitext:
    """Parse wikitext through the registered implementation.

    Raises:
        ParserNotConfigured: If no parser app has registered an implementation.
    """
    if _IMPLEMENTATION is None:
        raise ParserNotConfigured()
    cache = _PARSE_CACHE.get()
    if cache is not None:
        cached = cache.get(("wikitext", wikitext))
        if isinstance(cached, ParsedWikitext):
            return cached
    parsed = _IMPLEMENTATION.parse(wikitext)
    if cache is not None:
        cache[("wikitext", wikitext)] = parsed
    return parsed


def parse_markdown_facts(markdown: str) -> ParsedMarkdown:
    """Parse native Markdown through the registered implementation.

    Raises:
        ParserNotConfigured: If no parser app has registered an implementation.
    """
    if _IMPLEMENTATION is None:
        raise ParserNotConfigured()
    cache = _PARSE_CACHE.get()
    if cache is not None:
        cached = cache.get(("markdown", markdown))
        if isinstance(cached, ParsedMarkdown):
            return cached
    parsed = _IMPLEMENTATION.parse_markdown(markdown)
    if cache is not None:
        cache[("markdown", markdown)] = parsed
    return parsed


def render_wikitext(
    wikitext: str,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
    existing_titles: Set[str] | None = None,
    thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
    media_map: Mapping[str, str] | None = None,
) -> str:
    """Render wikitext to escaped HTML through the registered implementation.

    ``interwiki_map`` maps a case-folded prefix to an absolute http(s) URL template
    containing ``$1``. Callers that render article text pass
    :func:`apps.core.services.interwiki.interwiki_render_map`; the renderer never
    queries the database itself. ``existing_titles`` is an optional set of
    renderer title keys (``apps.parser.render.title_key``) used to mark internal
    links to non-existent pages with ``class="new"``; callers resolve the
    document's link targets and build the set.

    ``thumbnail_map`` and ``media_map`` are optional renderer hints: a numeric
    width may use a resolved thumbnail URL, and an allowlisted audio/video MIME
    type selects media markup. The Rust render service honours both maps (as
    the ``thumbnails``/``media`` request objects); older services ignore the
    unknown fields and keep the original image URL.

    Raises:
        ParserNotConfigured: If no parser app has registered an implementation.
    """
    if _IMPLEMENTATION is None:
        raise ParserNotConfigured()
    return _IMPLEMENTATION.render_html(
        wikitext,
        link_prefix=link_prefix,
        image_map=image_map,
        interwiki_map=interwiki_map,
        existing_titles=existing_titles,
        thumbnail_map=thumbnail_map,
        media_map=media_map,
    )


def render_markdown_text(
    text: str,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
    existing_titles: Set[str] | None = None,
    thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
    media_map: Mapping[str, str] | None = None,
) -> str:
    """Render native Markdown through the registered parser implementation.

    ``thumbnail_map`` and ``media_map`` are optional renderer hints with the same
    meaning as in :func:`render_wikitext`; the Rust Markdown service honours
    them like the wikitext renderer.
    ``existing_titles`` marks wiki links to missing pages with ``class="new"``
    exactly like the wikitext path, so red links work in native Markdown too.

    Raises:
        ParserNotConfigured: If no parser app has registered an implementation.
    """
    if _IMPLEMENTATION is None:
        raise ParserNotConfigured()
    return _IMPLEMENTATION.render_markdown(
        text,
        link_prefix=link_prefix,
        image_map=image_map,
        interwiki_map=interwiki_map,
        existing_titles=existing_titles,
        thumbnail_map=thumbnail_map,
        media_map=media_map,
    )


def render_code_text(text: str, content_model: str) -> str:
    """Render a code-model main slot as escaped code with a model label.

    CSS, JavaScript and JSON main slots are never executed or parsed as wikitext.
    The source is HTML-escaped, the language is attached as a ``language-*`` class
    for optional client-side highlighting, and a visible label names the model.
    The trusted injection path for ``Djanki:Common.css``/``Common.js`` reads the
    stored text directly and does not call this function.
    """
    label = CODE_CONTENT_MODEL_LABELS.get(content_model, content_model.upper())
    language = escape(content_model)
    return (
        f'<div class="code-view" data-content-model="{language}">'
        f'<p class="code-view__model">{escape(label)}</p>'
        f'<pre class="code-view__pre"><code class="language-{language}">'
        f"{escape(text)}</code></pre>"
        f"</div>"
    )
