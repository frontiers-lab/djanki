"""The reference wikitext HTML renderer for contract render-v1.

The renderer is deliberately small and safe. It escapes every input character and
only emits the tags it generates: ``p``, ``h1``-``h6``, ``ul``, ``ol``, ``li``,
``a``, ``strong``, ``em``, ``sup``, ``sub``, ``span``, ``pre``, ``code``, ``br``,
``hr``, ``blockquote``, ``table``, ``tr``, ``th``, ``td``, ``caption``, ``div``,
``img``, ``figure``, ``figcaption``, ``audio`` and ``video``. Raw HTML in the
source is never passed through. Templates are expanded before rendering by
``apps.template``, so references defined inside transcluded templates reach this
renderer and are collected with the page's own references.

The contract is ``docs/contracts/render-v1.md``; the canonical cases are
``apps/parser/contracts/render-v1.json``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from urllib.parse import quote

from django.utils.html import escape

from apps.core.namespaces import namespace_name
from apps.core.titles import render_title_key as title_key

_LIST_RE = re.compile(r"^(?P<marks>[*#]+)\s*(?P<text>.*)$")
_DEFINITION_RE = re.compile(r"^(?P<mark>[;:])\s*(?P<text>.*)$")
_INLINE_LINK_RE = re.compile(
    r"\[\[(?P<target>[^\[\]|]+)(?:\|(?P<label>[^\[\]]*))?\]\]"
    r"|\[(?P<url>https?://[^\s\]]+)(?:\s+(?P<external_label>[^\]]+))?\]"
)
_EMPHASIS_RE = re.compile(r"('''.*?'''|''.*?'')", re.DOTALL)
_HEADING_LINK_RE = re.compile(r"\[\[([^\[\]|]+)(?:\|([^\[\]]*))?\]\]")
_TOKEN_RE = re.compile(r"\x00([A-Z]+)(\d*)\x00")
_TOKEN_IN_TEXT_RE = re.compile(r"\x00[A-Z]+\d*\x00")
_SIZE_RE = re.compile(r"^(?:(\d+))?x(?:(\d+))?px$")
_PLAIN_WIDTH_RE = re.compile(r"^(\d+)px$")
_UPRIGHT_RE = re.compile(r"^upright=\d+(?:\.\d+)?$")

_SYNTAX_HIGHLIGHT_TAGS = {"syntaxhighlight", "source"}
_VERBATIM_TAGS = {"nowiki", "pre", "code"}
_LANGUAGE_RE = re.compile(r"^[A-Za-z0-9_+.-]+$")
_ALIGNMENTS = {"left", "right", "center", "none"}
_CELL_ATTRIBUTES = ("class", "id", "style", "colspan", "rowspan", "scope")
_TABLE_ATTRIBUTES = ("class", "id", "style")
_SCOPES = {"row", "col", "rowgroup", "colgroup"}
_REFLIST_TOKEN = "\x00REFLIST\x00"
_TOC_MARKER = "__TOC__"
_WIKI_TEXT_TAG = frozenset({"sup", "sub"})


@dataclass(frozen=True)
class _RenderContext:
    """Inputs shared by every block and inline helper."""

    link_prefix: str = "/wiki/"
    image_map: Mapping[str, str] = field(default_factory=dict)
    interwiki_map: Mapping[str, str] = field(default_factory=dict)
    existing_titles: Set[str] | None = None
    thumbnail_map: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    media_map: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _PreparedDocument:
    """Expanded source with verbatim elements replaced by opaque tokens.

    ``token_numbers`` maps each ``\\x00REF<n>\\x00`` token to its 1-based footnote
    number; repeated named references share one number. The other tuples hold the
    already-rendered HTML (or escaped text) for their token family. ``marker_seen``
    records whether the page contained a ``<references/>`` marker so a page
    without one can get the documented trailing References section.
    """

    text: str
    code_blocks: tuple[str, ...]
    pre_blocks: tuple[str, ...]
    nowiki_texts: tuple[str, ...]
    code_tags: tuple[str, ...]
    ref_entries: tuple[str, ...]
    token_numbers: tuple[int, ...]
    marker_seen: bool


@dataclass(frozen=True)
class _ImageOptions:
    """Normalized image-link parameters for one mapped file."""

    figure: bool
    width: str | None
    height: str | None
    alignment: str | None
    upright: bool
    caption: str | None


@dataclass
class _ListItem:
    """One list item with an optional nested list."""

    text: str
    children: "_ListBlock | None" = None


@dataclass
class _ListBlock:
    """One rendered list level."""

    kind: str
    items: list[_ListItem] = field(default_factory=list)


@dataclass(frozen=True)
class _Heading:
    """One heading in document order with its unique anchor id."""

    level: int
    text: str
    slug: str


def parse_heading(line: str) -> tuple[int, str] | None:
    """Return ``(level, text)`` for a heading line, or ``None``.

    The scan is linear and uses no backtracking regex, so a hostile document
    cannot force quadratic work.
    """
    stripped = line.strip()
    if len(stripped) < 3 or stripped[0] != "=":
        return None
    level = 0
    while level < len(stripped) and stripped[level] == "=":
        level += 1
    if level > 6 or level == len(stripped):
        return None
    closing = 0
    end = len(stripped)
    while end - closing - 1 >= level and stripped[end - closing - 1] == "=":
        closing += 1
    if closing != level:
        return None
    text = stripped[level : end - closing].strip()
    if not text:
        return None
    return level, text


def slugify_heading(text: str) -> str:
    """Return the MediaWiki-style anchor id for one heading's source text.

    Link markup becomes its label, emphasis quotes and any HTML tag disappear,
    spaces become underscores, and only Unicode letters, digits, ``_``, ``-``
    and ``.`` survive. An empty result becomes ``section``.
    """

    def link_label(match: re.Match[str]) -> str:
        caption = match.group(2)
        return caption if caption else match.group(1)

    value = _HEADING_LINK_RE.sub(link_label, text)
    value = value.replace("'''", "").replace("''", "")
    value = re.sub(r"<[^>]*>", "", value)
    value = _TOKEN_IN_TEXT_RE.sub("", value)
    value = " ".join(value.split())
    value = value.replace(" ", "_")
    slug = "".join(
        character for character in value if character.isalnum() or character in {"_", "-", "."}
    )
    return slug or "section"


def table_of_contents(wikitext: str) -> str:
    """Return the table of contents for ``wikitext`` without rendering its body.

    The result is the same ``div.toc`` block emitted for a ``__TOC__`` marker.
    An empty string is returned when the document has no headings.
    """
    text = (wikitext or "").replace("\r\n", "\n").replace("\r", "\n")
    document = _prepare_document(text)
    return _render_toc(_heading_plan(document.text))


def render_wikitext_html(
    wikitext: str,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
    existing_titles: Set[str] | None = None,
    thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
    media_map: Mapping[str, str] | None = None,
) -> str:
    """Render one wikitext document to escaped HTML.

    ``link_prefix`` is prepended to internal-link targets; the default matches the
    browser route. ``interwiki_map`` maps a case-folded interwiki prefix to an
    absolute http(s) URL template containing ``$1``; a matching
    ``[[prefix:Target]]`` becomes an external link instead of an internal one.
    ``existing_titles`` is an optional set of renderer title keys (see
    :func:`title_key`); when it is supplied, an internal link whose key is absent
    gets ``class="new"``. Every source character outside generated tags is
    escaped.

    ``thumbnail_map`` maps a file name to ``{width: url}``; when a link requests a
    numeric width and the map has that width, the thumbnail URL replaces the
    original image URL. ``media_map`` maps a file name to its MIME type, so an
    allowlisted audio/video file renders as ``<audio controls>`` or
    ``<video controls>`` instead of an ``img``. Both maps default to empty, which
    preserves the original-URL and image behaviour.
    """
    ctx = _RenderContext(
        link_prefix=link_prefix,
        image_map=image_map or {},
        interwiki_map=interwiki_map or {},
        existing_titles=existing_titles,
        thumbnail_map=thumbnail_map or {},
        media_map=media_map or {},
    )
    text = (wikitext or "").replace("\r\n", "\n").replace("\r", "\n")
    document = _prepare_document(text)
    text = document.text
    headings = _heading_plan(text)
    blocks: list[str] = []
    paragraph: list[str] = []
    list_lines: list[tuple[str, str]] = []
    definition_lines: list[tuple[str, str]] = []
    heading_cursor = 0
    used_slugs: set[str] = set()

    def flush_paragraph() -> None:
        if paragraph:
            body = "\n".join(_render_inline(line, ctx) for line in paragraph).strip()
            if body:
                blocks.append(f"<p>{body}</p>")
            paragraph.clear()

    def flush_list() -> None:
        if list_lines:
            blocks.append(_render_list(list_lines, ctx))
            list_lines.clear()

    def flush_definitions() -> None:
        if definition_lines:
            blocks.append(_render_definitions(definition_lines, ctx))
            definition_lines.clear()

    lines = text.split("\n")
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if not line.strip():
            flush_paragraph()
            flush_list()
            flush_definitions()
            continue

        stripped = line.strip()
        block_html = _standalone_block_html(stripped, document)
        if block_html is not None:
            flush_paragraph()
            flush_list()
            flush_definitions()
            blocks.append(block_html)
            continue

        if stripped == _REFLIST_TOKEN:
            flush_paragraph()
            flush_list()
            flush_definitions()
            blocks.append(_render_references_list(document.ref_entries, ctx))
            continue

        if stripped == _TOC_MARKER:
            flush_paragraph()
            flush_list()
            flush_definitions()
            blocks.append(_render_toc(headings))
            continue

        if stripped.startswith("{|"):
            flush_paragraph()
            flush_list()
            flush_definitions()
            table_lines = [line]
            depth = 1
            while index < len(lines):
                table_lines.append(lines[index])
                stripped_line = lines[index].strip()
                if stripped_line.startswith("{|"):
                    depth += 1
                elif stripped_line.startswith("|}"):
                    depth -= 1
                index += 1
                if depth == 0:
                    break
            blocks.append(_render_table(table_lines, ctx))
            continue

        gallery = _collect_gallery(lines, index, stripped)
        if gallery is not None:
            flush_paragraph()
            flush_list()
            flush_definitions()
            gallery_lines, index = gallery
            blocks.append(_render_gallery(gallery_lines, ctx))
            continue

        if _is_horizontal_rule(stripped):
            flush_paragraph()
            flush_list()
            flush_definitions()
            blocks.append("<hr>")
            continue

        heading = parse_heading(line)
        if heading is not None:
            flush_paragraph()
            flush_list()
            flush_definitions()
            level, heading_text = heading
            if heading_cursor < len(headings):
                slug = headings[heading_cursor].slug
            else:  # pragma: no cover - defensive, the two scans share their rules
                slug = _unique_heading_slug(slugify_heading(heading_text), used_slugs)
            heading_cursor += 1
            used_slugs.add(slug)
            body = _render_inline(heading_text, ctx)
            blocks.append(f'<h{level} id="{escape(slug)}">{body}</h{level}>')
            continue

        list_match = _LIST_RE.match(line)
        if list_match is not None:
            flush_paragraph()
            flush_definitions()
            list_lines.append((list_match.group("marks"), list_match.group("text")))
            continue

        definition_match = _DEFINITION_RE.match(line)
        if definition_match is not None:
            flush_paragraph()
            flush_list()
            definition_lines.append(
                (definition_match.group("mark"), definition_match.group("text"))
            )
            continue

        flush_list()
        flush_definitions()
        paragraph.append(line.strip())

    flush_paragraph()
    flush_list()
    flush_definitions()
    html = _substitute_tokens("\n".join(blocks), document, ctx)
    if document.ref_entries and not document.marker_seen:
        references = _render_references_list(document.ref_entries, ctx)
        if html:
            html = f"{html}\n<h2>References</h2>\n{references}"
        else:
            html = f"<h2>References</h2>\n{references}"
    return html


def render_table_of_contents(wikitext: str) -> str:
    """Alias of :func:`table_of_contents` kept for descriptive call sites."""
    return table_of_contents(wikitext)


def _prepare_document(text: str) -> _PreparedDocument:
    """Extract verbatim elements and references into opaque tokens.

    Verbatim elements are extracted first so ``<ref>``, link or emphasis text
    inside ``<nowiki>``, ``<pre>``, ``<code>``, ``<syntaxhighlight>`` and
    ``<source>`` is never interpreted. Reference collection then scans the whole
    expanded document, which is why references transcluded from templates are
    included.
    """
    (
        text,
        code_blocks,
        pre_blocks,
        nowiki_texts,
        code_tags,
    ) = _extract_verbatim(text)
    text, entries, token_numbers, marker_seen = _collect_references(text)
    return _PreparedDocument(
        text=text,
        code_blocks=tuple(code_blocks),
        pre_blocks=tuple(pre_blocks),
        nowiki_texts=tuple(nowiki_texts),
        code_tags=tuple(code_tags),
        ref_entries=tuple(entries),
        token_numbers=tuple(token_numbers),
        marker_seen=marker_seen,
    )


def _token_index(text: str, prefix: str) -> int | None:
    """Return the index encoded in a standalone ``\\x00PREFIX<n>\\x00`` token."""
    if not (text.startswith("\x00") and text.endswith("\x00")):
        return None
    inner = text[1:-1]
    if not inner.startswith(prefix):
        return None
    try:
        return int(inner[len(prefix) :])
    except ValueError:
        return None


def _standalone_block_html(stripped: str, document: _PreparedDocument) -> str | None:
    """Return pre-rendered HTML when the line is a block-level verbatim token."""
    code_index = _token_index(stripped, "CODE")
    if code_index is not None and 0 <= code_index < len(document.code_blocks):
        return document.code_blocks[code_index]
    pre_index = _token_index(stripped, "PRE")
    if pre_index is not None and 0 <= pre_index < len(document.pre_blocks):
        return document.pre_blocks[pre_index]
    return None


def _is_horizontal_rule(stripped: str) -> bool:
    """Return whether a line is a MediaWiki ``----`` horizontal rule."""
    return len(stripped) >= 4 and set(stripped) == {"-"}


def _collect_gallery(lines: list[str], index: int, stripped: str) -> tuple[list[str], int] | None:
    """Return the gallery body and the index after its closing line, or ``None``.

    ``None`` means the line is not a gallery start, or an opening tag has no
    matching ``</gallery>`` line; in both cases the caller keeps the line as
    ordinary paragraph text.
    """
    if not stripped.startswith("<"):
        return None
    tag = _start_tag_at(stripped, 0)
    if tag is None or tag[0] != "gallery":
        return None
    if tag[2]:
        return [], index
    for cursor in range(index, len(lines)):
        if lines[cursor].strip().casefold() == "</gallery>":
            return lines[index:cursor], cursor + 1
    return None


def _start_tag_at(text: str, index: int) -> tuple[str, str, bool, int] | None:
    """Return ``(name, attributes, self_closing, end)`` for a start tag.

    The parser is deliberately small and linear: tag names are ASCII, quoted
    attribute values may contain ``>``, and an unterminated tag returns ``None``.
    """
    if index >= len(text) or text[index] != "<":
        return None
    cursor = index + 1
    if cursor >= len(text) or not text[cursor].isascii() or not text[cursor].isalpha():
        return None
    while cursor < len(text) and text[cursor].isascii() and text[cursor].isalnum():
        cursor += 1
    name = text[index + 1 : cursor].casefold()
    attributes_start = cursor
    quote_char: str | None = None
    while cursor < len(text):
        char = text[cursor]
        if quote_char is not None:
            if char == quote_char:
                quote_char = None
        elif char in {'"', "'"}:
            quote_char = char
        elif char == ">":
            break
        cursor += 1
    if cursor >= len(text):
        return None
    raw_attributes = text[attributes_start:cursor]
    trimmed = raw_attributes.rstrip()
    self_closing = trimmed.endswith("/")
    attributes = trimmed[:-1].rstrip() if self_closing else raw_attributes
    return name, attributes, self_closing, cursor + 1


def _find_closing_tag(text: str, start: int, name: str) -> tuple[int, int] | None:
    """Return ``(start, end)`` offsets of the next closing tag named ``name``."""
    pattern = re.compile(r"</" + re.escape(name) + r"\s*>", re.IGNORECASE)
    match = pattern.search(text, start)
    if match is None:
        return None
    return match.start(), match.end()


def _tag_attribute(attributes: str, key: str) -> str | None:
    """Return the value of an unquoted or quoted attribute, or ``None``."""
    pattern = re.compile(
        r"(?<![\w-])" + re.escape(key) + r"\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s/>]+))",
        re.IGNORECASE,
    )
    match = pattern.search(attributes)
    if match is None:
        return None
    for group in (1, 2, 3):
        value = match.group(group)
        if value is not None:
            return value.strip()
    return None


def _extract_verbatim(
    text: str,
) -> tuple[str, list[str], list[str], list[str], list[str]]:
    """Replace verbatim elements and ``br``/``hr`` tags with opaque tokens.

    Returns the rewritten text plus the rendered ``code`` blocks,
    ``pre`` blocks, escaped ``nowiki`` text and inline ``code`` tags.
    """
    code_blocks: list[str] = []
    pre_blocks: list[str] = []
    nowiki_texts: list[str] = []
    code_tags: list[str] = []
    output: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "<":
            tag = _start_tag_at(text, index)
            if tag is not None:
                name, attributes, self_closing, end = tag
                if name in {"br", "hr"}:
                    output.append("\x00BR\x00" if name == "br" else "\x00HR\x00")
                    index = end
                    continue
                if name in _VERBATIM_TAGS:
                    if self_closing:
                        content = ""
                        next_index = end
                    else:
                        closing = _find_closing_tag(text, end, name)
                        if closing is None:
                            output.append(escape(text[index:end]))
                            index = end
                            continue
                        content = text[end : closing[0]]
                        next_index = closing[1]
                    if name == "nowiki":
                        token = len(nowiki_texts)
                        nowiki_texts.append(escape(content))
                        output.append(f"\x00NOWIKI{token}\x00")
                    elif name == "pre":
                        token = len(pre_blocks)
                        pre_blocks.append(f"<pre>{escape(content)}</pre>")
                        output.append(f"\x00PRE{token}\x00")
                    else:
                        token = len(code_tags)
                        code_tags.append(f"<code>{escape(content)}</code>")
                        output.append(f"\x00CODETAG{token}\x00")
                    index = next_index
                    continue
                if name in _SYNTAX_HIGHLIGHT_TAGS:
                    if self_closing:
                        token = len(code_blocks)
                        code_blocks.append(_render_code_block("", attributes))
                        output.append(f"\x00CODE{token}\x00")
                        index = end
                        continue
                    closing = _find_closing_tag(text, end, name)
                    if closing is None:
                        output.append(text[index:end])
                        index = end
                        continue
                    token = len(code_blocks)
                    code_blocks.append(_render_code_block(text[end : closing[0]], attributes))
                    output.append(f"\x00CODE{token}\x00")
                    index = closing[1]
                    continue
        output.append(text[index])
        index += 1
    return "".join(output), code_blocks, pre_blocks, nowiki_texts, code_tags


def _render_code_block(code: str, attributes: str) -> str:
    """Render escaped code with a language class when the attribute is valid."""
    language = _tag_attribute(attributes, "lang") or _tag_attribute(attributes, "language")
    code_class = ""
    if language and _LANGUAGE_RE.fullmatch(language):
        code_class = f' class="language-{escape(language)}"'
    return f'<pre class="mw-highlight"><code{code_class}>{escape(code)}</code></pre>'


def _collect_references(
    text: str,
) -> tuple[str, list[str], list[int], bool]:
    """Replace ref/references elements with tokens and collect footnote entries.

    Entries keep document order. A named reference is registered on its first
    definition; later definitions and self-closing reuses map to that entry. A
    self-closing reference whose name was never defined still gets an entry with
    empty text, so numbering stays deterministic. ``<references/>`` bodies are
    ignored; only the marker position matters.
    """
    output: list[str] = []
    entries: list[str] = []
    numbers: dict[str, int] = {}
    token_numbers: list[int] = []
    marker_seen = False
    index = 0
    while index < len(text):
        if text[index] == "<":
            tag = _start_tag_at(text, index)
            if tag is not None:
                name, attributes, self_closing, end = tag
                if name == "ref":
                    if self_closing:
                        body = ""
                        next_index = end
                    else:
                        closing = _find_closing_tag(text, end, name)
                        if closing is None:
                            output.append(text[index:end])
                            index = end
                            continue
                        body = text[end : closing[0]].strip()
                        next_index = closing[1]
                    token = len(token_numbers)
                    token_numbers.append(
                        _register_reference(
                            entries,
                            numbers,
                            _tag_attribute(attributes, "name"),
                            body,
                        )
                    )
                    output.append(f"\x00REF{token}\x00")
                    index = next_index
                    continue
                if name == "references":
                    marker_seen = True
                    output.append(_REFLIST_TOKEN)
                    if self_closing:
                        index = end
                    else:
                        closing = _find_closing_tag(text, end, name)
                        index = end if closing is None else closing[1]
                    continue
        output.append(text[index])
        index += 1
    return "".join(output), entries, token_numbers, marker_seen


def _register_reference(
    entries: list[str],
    numbers: dict[str, int],
    name: str | None,
    content: str,
) -> int:
    """Return the 1-based footnote number for a reference, reusing names."""
    if name:
        existing = numbers.get(name)
        if existing is not None:
            if content and not entries[existing - 1]:
                entries[existing - 1] = content
            return existing
        entries.append(content)
        numbers[name] = len(entries)
        return len(entries)
    entries.append(content)
    return len(entries)


def _render_reference_sup(number: int) -> str:
    """Render one inline citation marker linking to its footnote."""
    return f'<sup class="reference"><a href="#cite_note-{number}">[{number}]</a></sup>'


def _render_references_list(
    entries: tuple[str, ...] | list[str],
    ctx: _RenderContext,
) -> str:
    """Render the numbered references list shown at a ``references`` marker."""
    items: list[str] = []
    for number, content in enumerate(entries, start=1):
        rendered = _render_inline(content, ctx) if content else ""
        items.append(
            f'<li id="cite_note-{number}"><span class="reference-text">{rendered}</span></li>'
        )
    return f'<ol class="references">{"".join(items)}</ol>'


def _substitute_tokens(html: str, document: _PreparedDocument, ctx: _RenderContext) -> str:
    """Replace reference, verbatim, rule and references-marker tokens with HTML."""

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        raw_index = match.group(2)
        if name == "REF" and raw_index:
            return _render_reference_sup(document.token_numbers[int(raw_index)])
        if name == "CODE" and raw_index:
            return document.code_blocks[int(raw_index)]
        if name == "PRE" and raw_index:
            return document.pre_blocks[int(raw_index)]
        if name == "NOWIKI" and raw_index:
            return document.nowiki_texts[int(raw_index)]
        if name == "CODETAG" and raw_index:
            return document.code_tags[int(raw_index)]
        if name == "BR" and not raw_index:
            return "<br>"
        if name == "HR" and not raw_index:
            return "<hr>"
        if name == "REFLIST" and not raw_index:
            return _render_references_list(document.ref_entries, ctx)
        return match.group(0)

    return _TOKEN_RE.sub(replace, html)


def _heading_plan(text: str) -> list[_Heading]:
    """Return every real heading with a unique slug, skipping table contents."""
    headings: list[_Heading] = []
    used: set[str] = set()
    table_depth = 0
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("{|"):
            table_depth += 1
            continue
        if stripped.startswith("|}"):
            table_depth = max(0, table_depth - 1)
            continue
        if table_depth:
            continue
        parsed = parse_heading(line)
        if parsed is None:
            continue
        level, heading_text = parsed
        slug = _unique_heading_slug(slugify_heading(heading_text), used)
        used.add(slug)
        headings.append(_Heading(level=level, text=heading_text, slug=slug))
    return headings


def _unique_heading_slug(base: str, used: set[str]) -> str:
    """Return ``base`` or the first free ``base_N`` suffix not in ``used``."""
    slug = base
    suffix = 2
    while slug in used:
        slug = f"{base}_{suffix}"
        suffix += 1
    return slug


def _render_toc(headings: list[_Heading]) -> str:
    """Render a flat ``div.toc`` block linking to every heading anchor."""
    if not headings:
        return ""
    items = "".join(
        f'<li><a href="#{escape(heading.slug)}">'
        f"{escape(_heading_visible_text(heading.text))}</a></li>"
        for heading in headings
    )
    return f'<div class="toc"><ul>{items}</ul></div>'


def _heading_visible_text(text: str) -> str:
    """Return heading source with link markup and emphasis reduced to text."""
    value = _HEADING_LINK_RE.sub(
        lambda match: match.group(2) if match.group(2) else match.group(1),
        text,
    )
    value = value.replace("'''", "").replace("''", "")
    return _TOKEN_IN_TEXT_RE.sub("", value)


def _render_table(lines: list[str], ctx: _RenderContext) -> str:
    """Render a ``{| ... |}`` table, including nested tables.

    Supports ``|-`` rows, ``!`` header and ``|`` data cells split by ``!!``/``||``,
    ``|+`` captions, nested ``{| ... |}`` blocks inside the current cell, and the
    ``class``/``id``/``style``/``colspan``/``rowspan``/``scope`` attributes. Every
    attribute value is escaped; unknown attributes are ignored.
    """
    rows: list[list[tuple[str, dict[str, str], str]]] = []
    caption: str | None = None
    table_attributes: dict[str, str] = {}
    nested_tables: list[str] = []
    current: list[tuple[str, dict[str, str], str]] | None = None
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        position = index
        index += 1
        if stripped.startswith("{|"):
            if position == 0:
                table_attributes = _parse_attributes(stripped[2:], _TABLE_ATTRIBUTES)
                continue
            block: list[str] = []
            depth = 0
            while position < len(lines):
                block.append(lines[position])
                inner = lines[position].strip()
                if inner.startswith("{|"):
                    depth += 1
                elif inner.startswith("|}"):
                    depth -= 1
                position += 1
                if depth == 0:
                    break
            index = position
            if current is None:
                current = []
                rows.append(current)
            if not current:
                current.append(("td", {}, ""))
            kind, attributes, text = current[-1]
            token = f"\x00TABLE{len(nested_tables)}\x00"
            current[-1] = (kind, attributes, f"{text} {token}".strip())
            nested_tables.append(_render_table(block, ctx))
            continue
        if not stripped or stripped.startswith("|}"):
            continue
        if stripped.startswith("|+"):
            caption = stripped[2:].strip()
            continue
        if stripped.startswith("|-"):
            current = []
            rows.append(current)
            continue
        if stripped.startswith("!"):
            if current is None:
                current = []
                rows.append(current)
            current.extend(_split_cell(part, "th") for part in stripped[1:].split("!!"))
            continue
        if stripped.startswith("|"):
            if current is None:
                current = []
                rows.append(current)
            current.extend(_split_cell(part, "td") for part in stripped[1:].split("||"))
            continue
        if current:
            kind, attributes, text = current[-1]
            current[-1] = (kind, attributes, f"{text} {stripped}".strip())

    opening = f"<table{_attribute_html(table_attributes)}>"
    parts = [opening]
    if caption:
        parts.append(f"<caption>{_render_inline(caption, ctx)}</caption>")
    for row in rows:
        if not row:
            continue
        parts.append("<tr>")
        for kind, attributes, text in row:
            rendered = _render_inline(text, ctx)
            for nested_index, nested_html in enumerate(nested_tables):
                rendered = rendered.replace(f"\x00TABLE{nested_index}\x00", nested_html)
            parts.append(f"<{kind}{_attribute_html(attributes)}>{rendered}</{kind}>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def _parse_attributes(fragment: str, keys: tuple[str, ...]) -> dict[str, str]:
    """Return the whitelisted, validated attributes present in ``fragment``."""
    attributes: dict[str, str] = {}
    for key in keys:
        value = _tag_attribute(fragment, key)
        if value is None or not value:
            continue
        if key in {"rowspan", "colspan"}:
            if not value.isdigit() or int(value) <= 0:
                continue
        if key == "scope" and value.casefold() not in _SCOPES:
            continue
        attributes[key] = value
    return attributes


def _attribute_html(attributes: dict[str, str]) -> str:
    """Render whitelisted attributes in contract order with escaped values."""
    if not attributes:
        return ""
    ordered = [key for key in _CELL_ATTRIBUTES if key in attributes]
    return " " + " ".join(f'{key}="{escape(attributes[key])}"' for key in ordered)


def _split_cell(part: str, kind: str) -> tuple[str, dict[str, str], str]:
    """Split ``class="x" | content`` cell attributes from the cell text."""
    left, separator, right = part.partition("|")
    if separator and "=" in left and len(left) < 300:
        return kind, _parse_attributes(left, _CELL_ATTRIBUTES), right.strip()
    return kind, {}, part.strip()


def _render_definitions(lines: list[tuple[str, str]], ctx: _RenderContext) -> str:
    """Render consecutive ``;``/``:`` lines as a definition list."""
    parts = ["<dl>"]
    for mark, text in lines:
        if mark == ";":
            term, separator, definition = text.partition(":")
            parts.append(f"<dt>{_render_inline(term.strip(), ctx)}</dt>")
            if separator:
                parts.append(f"<dd>{_render_inline(definition.strip(), ctx)}</dd>")
        else:
            parts.append(f"<dd>{_render_inline(text.strip(), ctx)}</dd>")
    parts.append("</dl>")
    return "".join(parts)


def _render_list(lines: list[tuple[str, str]], ctx: _RenderContext) -> str:
    """Render consecutive list lines into nested ``ul``/``ol`` blocks."""
    roots: list[_ListBlock] = []
    stack: list[tuple[int, _ListBlock]] = []
    for marks, text in lines:
        depth = len(marks)
        kind = "ul" if marks[-1] == "*" else "ol"
        while stack and stack[-1][0] > depth:
            stack.pop()
        if stack and stack[-1][0] == depth:
            block = stack[-1][1]
            if block.kind != kind:
                stack.pop()
                block = _attach_list(roots, stack, kind)
        else:
            block = _attach_list(roots, stack, kind)
        stack.append((depth, block))
        block.items.append(_ListItem(text))
    return "".join(_render_list_block(block, ctx) for block in roots)


def _attach_list(
    roots: list[_ListBlock], stack: list[tuple[int, _ListBlock]], kind: str
) -> _ListBlock:
    """Create a list block under the current parent item, or at the root."""
    block = _ListBlock(kind)
    if stack:
        stack[-1][1].items[-1].children = block
    else:
        roots.append(block)
    return block


def _render_list_block(block: _ListBlock, ctx: _RenderContext) -> str:
    """Render one list block and its nested children."""
    items = "".join(
        f"<li>{_render_inline(item.text, ctx)}"
        f"{_render_list_block(item.children, ctx) if item.children else ''}</li>"
        for item in block.items
    )
    return f"<{block.kind}>{items}</{block.kind}>"


def _render_gallery(lines: list[str], ctx: _RenderContext) -> str:
    """Render a ``<gallery>`` body as a simple ``ul.gallery`` image list.

    Each non-empty line is ``name`` or ``name|caption``. A name present in the
    caller's image map becomes an ``img`` plus an optional
    ``span.gallery-caption``; an unmapped entry stays escaped plain text.
    """
    items: list[str] = []
    for raw in lines:
        entry = raw.strip()
        if not entry:
            continue
        parts = entry.split("|")
        name = parts[0].strip()
        caption = "|".join(parts[1:]).strip()
        url = ctx.image_map.get(name)
        if url is None:
            url = ctx.image_map.get(_file_lookup_name(name))
        if url is None:
            items.append(f"<li>{escape(entry)}</li>")
            continue
        alt = caption or _file_lookup_name(name)
        image = f'<img src="{escape(url)}" alt="{escape(alt)}">'
        if caption:
            items.append(
                f'<li>{image}<span class="gallery-caption">'
                f"{_render_inline(caption, ctx)}</span></li>"
            )
        else:
            items.append(f"<li>{image}</li>")
    return f'<ul class="gallery">{"".join(items)}</ul>'


def _file_lookup_name(name: str) -> str:
    """Return a gallery/file name without a ``File:`` or ``Image:`` prefix."""
    prefix, separator, remainder = name.partition(":")
    if separator:
        file_name = (namespace_name(6) or "File").replace("_", " ").casefold()
        if prefix.strip().replace("_", " ").casefold() in {file_name, "image"}:
            return remainder.strip()
    return name.strip()


def _render_inline(text: str, ctx: _RenderContext) -> str:
    """Render inline tags, links and emphasis, escaping all other text.

    ``<sup>``/``<sub>`` content is rendered recursively, so links and emphasis
    inside them work; every other raw HTML tag stays escaped text.
    """
    parts: list[str] = []
    cursor = 0
    search = 0
    while search < len(text):
        start = text.find("<", search)
        if start < 0:
            break
        tag = _start_tag_at(text, start)
        if tag is not None:
            name, _attributes, self_closing, end = tag
            if name in _WIKI_TEXT_TAG and not self_closing:
                closing = _find_closing_tag(text, end, name)
                if closing is not None:
                    parts.append(_render_inline_plain(text[cursor:start], ctx))
                    parts.append(f"<{name}>{_render_inline(text[end : closing[0]], ctx)}</{name}>")
                    cursor = closing[1]
                    search = cursor
                    continue
        search = start + 1
    parts.append(_render_inline_plain(text[cursor:], ctx))
    return "".join(parts)


def _render_inline_plain(text: str, ctx: _RenderContext) -> str:
    """Render links and emphasis in a text segment without nested HTML tags."""
    parts: list[str] = []
    cursor = 0
    for match in _INLINE_LINK_RE.finditer(text):
        parts.append(_render_emphasis(text[cursor : match.start()]))
        if match.group("url") is not None:
            parts.append(_render_external_link(match))
        else:
            parts.append(_render_link(match, ctx))
        cursor = match.end()
    parts.append(_render_emphasis(text[cursor:]))
    return "".join(parts)


def _render_image(
    image_url: str,
    filename: str,
    caption: str | None,
    thumbnails: Mapping[str, str] | None = None,
) -> str:
    """Render a mapped file as an image with the supported MediaWiki options.

    A numeric width uses ``thumbnails[width]`` when the caller supplied a
    thumbnail for that width; otherwise the original ``image_url`` is kept.
    """
    options = _file_parameters(caption)
    if options.width and thumbnails is not None:
        image_url = thumbnails.get(options.width, image_url)
    alt = options.caption or filename
    classes: list[str] = []
    if options.alignment:
        classes.append(f"mw-align-{options.alignment}")
    if options.upright:
        classes.append("mw-upright")
    class_attribute = f' class="{" ".join(classes)}"' if classes else ""
    width_attribute = f' width="{options.width}"' if options.width else ""
    height_attribute = f' height="{options.height}"' if options.height else ""
    image = (
        f'<img src="{escape(image_url)}" alt="{escape(alt)}"{class_attribute}'
        f"{width_attribute}{height_attribute}>"
    )
    if options.figure:
        figcaption = (
            f"<figcaption>{_render_emphasis(options.caption)}</figcaption>"
            if options.caption
            else ""
        )
        return f"<figure>{image}{figcaption}</figure>"
    return image


def _file_parameters(caption: str | None) -> _ImageOptions:
    """Return normalized image options from file-link parameters.

    ``thumb``/``thumbnail``, ``frame`` and ``frameless`` wrap the image in a
    ``figure``. ``frame`` ignores explicit sizes, matching MediaWiki. ``upright``
    only marks the image with ``mw-upright`` because the renderer does not know
    the file's intrinsic dimensions. ``left``/``right``/``center``/``none`` add a
    ``mw-align-*`` class. ``NNpx`` sets a width and ``NNxNNpx`` sets a width
    and/or height. The last unrecognized parameter is the caption.
    """
    if not caption:
        return _ImageOptions(
            figure=False, width=None, height=None, alignment=None, upright=False, caption=None
        )
    thumbnail = False
    frame = False
    frameless = False
    upright = False
    alignment: str | None = None
    width: str | None = None
    height: str | None = None
    caption_text: str | None = None
    for part in caption.split("|"):
        value = part.strip()
        if not value:
            continue
        lowered = value.casefold()
        if lowered in {"thumb", "thumbnail"}:
            thumbnail = True
        elif lowered == "frame":
            frame = True
        elif lowered == "frameless":
            frameless = True
        elif lowered == "border":
            continue
        elif lowered in _ALIGNMENTS:
            alignment = lowered
        elif lowered == "upright" or _UPRIGHT_RE.fullmatch(lowered):
            upright = True
        elif _SIZE_RE.fullmatch(lowered):
            match = _SIZE_RE.fullmatch(lowered)
            assert match is not None  # the branch condition proved it
            width = match.group(1)
            height = match.group(2)
            if width is None and height is None:  # pragma: no cover - regex excludes it
                continue
        elif _PLAIN_WIDTH_RE.fullmatch(lowered):
            width = lowered[:-2]
        else:
            caption_text = value
    if frame:
        width = None
        height = None
    return _ImageOptions(
        figure=thumbnail or frame or frameless,
        width=width,
        height=height,
        alignment=alignment,
        upright=upright,
        caption=caption_text,
    )


def _render_media(media_url: str, filename: str, mime_type: str) -> str:
    """Render a mapped audio/video file as a controls element.

    Only the ``audio/`` and ``video/`` prefixes select an element here; callers
    pass an allowlisted MIME type from the file service. The filename is escaped
    fallback text for clients that cannot play the media.
    """
    if mime_type.startswith("audio/"):
        return f'<audio controls src="{escape(media_url)}">{escape(filename)}</audio>'
    return f'<video controls src="{escape(media_url)}">{escape(filename)}</video>'


def render_wiki_link(
    raw_target: str,
    caption: str | None,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
    existing_titles: Set[str] | None = None,
    thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
    media_map: Mapping[str, str] | None = None,
) -> str:
    """Render one wiki link (``[[Target|caption]]``) to HTML.

    A target whose prefix (compared case-insensitively) appears in
    ``interwiki_map`` becomes an external link. The map value is an absolute URL
    template containing ``$1``; the target is URL-quoted into that placeholder. An
    unknown prefix keeps the ordinary internal-link behaviour. When
    ``existing_titles`` is supplied, an internal link absent from the set gets
    ``class="new"``.

    A File link with an entry in ``image_map`` renders media markup: an allowlisted
    audio or video MIME type in ``media_map`` becomes ``<audio controls>`` or
    ``<video controls>``, and anything else becomes an ``img``. A numeric width
    uses ``thumbnail_map[name][width]`` when present and otherwise keeps the
    original URL.
    """
    images = image_map or {}
    interwikis = interwiki_map or {}
    thumbnails = thumbnail_map or {}
    media = media_map or {}
    raw_target = (raw_target or "").strip()
    target = raw_target.split("#", 1)[0].strip()
    prefix, separator, remainder = target.partition(":")
    prefix_key = prefix.strip().replace("_", " ").casefold()
    if separator and raw_target[:1] != ":":
        template = interwikis.get(prefix.strip().casefold())
        url_target = remainder.strip()
        if template is not None and url_target:
            label = (caption if caption is not None else target).strip() or target or raw_target
            fragment = ""
            if "#" in raw_target:
                _, _, fragment_value = raw_target.partition("#")
                if fragment_value:
                    fragment = f"#{quote(fragment_value, safe='')}"
            href = template.replace("$1", quote(url_target.replace(" ", "_"), safe="/")) + fragment
            return (
                f'<a class="external" rel="nofollow" href="{escape(href)}">'
                f"{_render_emphasis(label)}</a>"
            )
    if separator:
        category_name = (namespace_name(14) or "Category").replace("_", " ").casefold()
        if prefix_key == category_name:
            return ""
        file_names = {
            (namespace_name(6) or "File").replace("_", " ").casefold(),
            "image",
        }
        if prefix_key in file_names:
            filename = remainder.strip() or target
            image_url = images.get(filename)
            if image_url is not None:
                mime_type = media.get(filename, "")
                if mime_type.startswith(("audio/", "video/")):
                    return _render_media(image_url, filename, mime_type)
                return _render_image(image_url, filename, caption, thumbnails.get(filename))
            href = f"{link_prefix}{quote(target.replace(' ', '_'), safe='')}"
            return f'<a class="file" href="{escape(href)}">{_render_emphasis(filename)}</a>'
    label = (caption if caption is not None else target).strip() or target or raw_target
    if not target:
        return _render_emphasis(label)
    class_attribute = ""
    if existing_titles is not None and title_key(target) not in existing_titles:
        class_attribute = ' class="new"'
    href = f"{link_prefix}{quote(target.replace(' ', '_'), safe='')}"
    return f'<a{class_attribute} href="{escape(href)}">{_render_emphasis(label)}</a>'


def _render_link(match: re.Match[str], ctx: _RenderContext) -> str:
    """Render one internal or interwiki link from a regex match."""
    return render_wiki_link(
        match.group("target"),
        match.group("label"),
        link_prefix=ctx.link_prefix,
        image_map=ctx.image_map,
        interwiki_map=ctx.interwiki_map,
        existing_titles=ctx.existing_titles,
        thumbnail_map=ctx.thumbnail_map,
        media_map=ctx.media_map,
    )


def _render_external_link(match: re.Match[str]) -> str:
    """Render one ``[https://url label]`` external link (http/https only)."""
    url = match.group("url")
    label = (match.group("external_label") or "").strip() or url
    return f'<a href="{escape(url)}" rel="nofollow">{_render_emphasis(label)}</a>'


def _render_emphasis(text: str) -> str:
    """Render ``'''bold'''`` and ``''italic''`` while escaping everything else."""
    parts: list[str] = []
    cursor = 0
    for match in _EMPHASIS_RE.finditer(text):
        parts.append(escape(text[cursor : match.start()]))
        token = match.group(0)
        if token.startswith("'''"):
            parts.append(f"<strong>{escape(token[3:-3])}</strong>")
        else:
            parts.append(f"<em>{escape(token[2:-2])}</em>")
        cursor = match.end()
    parts.append(escape(text[cursor:]))
    return "".join(parts)
