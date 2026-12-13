"""The first wikitext HTML renderer: headings, links, lists and emphasis.

The renderer is deliberately small and safe. It escapes every input character and
only emits the tags it generates: ``p``, ``h1``-``h6``, ``ul``, ``ol``, ``li``,
``a``, ``strong``, ``em``, ``sup``, ``span``, ``pre`` and ``code``. Raw HTML in the
source is never passed through. Templates are expanded before rendering by
``apps.template``, so references defined inside transcluded templates reach this
renderer and are collected with the page's own references.

The contract is ``docs/contracts/render-v1.md``; the canonical cases are
``apps/parser/contracts/render-v1.json``. Full MediaWiki rendering (image/file
links, general extension tags) is future work.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import quote

from django.utils.html import escape

from apps.core.namespaces import namespace_name

_LIST_RE = re.compile(r"^(?P<marks>[*#]+)\s*(?P<text>.*)$")
_DEFINITION_RE = re.compile(r"^(?P<mark>[;:])\s*(?P<text>.*)$")
_INLINE_LINK_RE = re.compile(
    r"\[\[(?P<target>[^\[\]|]+)(?:\|(?P<label>[^\[\]]*))?\]\]"
    r"|\[(?P<url>https?://[^\s\]]+)(?:\s+(?P<external_label>[^\]]+))?\]"
)
_EMPHASIS_RE = re.compile(r"('''.*?'''|''.*?'')", re.DOTALL)

_SYNTAX_HIGHLIGHT_TAGS = {"syntaxhighlight", "source"}
_LANGUAGE_RE = re.compile(r"^[A-Za-z0-9_+.-]+$")
_REFLIST_TOKEN = "\x00REFLIST\x00"
_TOKEN_RE = re.compile(r"\x00REF(\d+)\x00|\x00CODE(\d+)\x00|\x00REFLIST\x00")


@dataclass(frozen=True)
class _PreparedDocument:
    """Expanded source with highlighted code and references replaced by tokens.

    ``token_numbers`` maps each ``\\x00REF<n>\\x00`` token to its 1-based footnote
    number; repeated named references share one number. ``code_blocks`` holds the
    rendered ``pre``/``code`` HTML for each ``\\x00CODE<n>\\x00`` token.
    ``marker_seen`` records whether the page contained a ``<references/>`` marker,
    so a page without one can get the documented trailing References section.
    """

    text: str
    code_blocks: tuple[str, ...]
    ref_entries: tuple[str, ...]
    token_numbers: tuple[int, ...]
    marker_seen: bool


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


def render_wikitext_html(
    wikitext: str,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
) -> str:
    """Render one wikitext document to escaped HTML.

    ``link_prefix`` is prepended to internal-link targets; the default matches the
    browser route. ``interwiki_map`` maps a case-folded interwiki prefix to an
    absolute http(s) URL template containing ``$1``; a matching ``[[prefix:Target]]``
    becomes an external link instead of an internal one. Every source character
    outside generated tags is escaped.
    """
    image_map = image_map or {}
    interwiki_map = interwiki_map or {}
    text = (wikitext or "").replace("\r\n", "\n").replace("\r", "\n")
    document = _prepare_document(text)
    text = document.text
    blocks: list[str] = []
    paragraph: list[str] = []
    list_lines: list[tuple[str, str]] = []
    definition_lines: list[tuple[str, str]] = []

    def flush_paragraph() -> None:
        if paragraph:
            body = "\n".join(
                _render_inline(line, link_prefix, image_map, interwiki_map) for line in paragraph
            ).strip()
            if body:
                blocks.append(f"<p>{body}</p>")
            paragraph.clear()

    def flush_list() -> None:
        if list_lines:
            blocks.append(_render_list(list_lines, link_prefix, image_map, interwiki_map))
            list_lines.clear()

    def flush_definitions() -> None:
        if definition_lines:
            blocks.append(
                _render_definitions(definition_lines, link_prefix, image_map, interwiki_map)
            )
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
        code_index = _token_index(stripped, "CODE")
        if code_index is not None and 0 <= code_index < len(document.code_blocks):
            flush_paragraph()
            flush_list()
            flush_definitions()
            blocks.append(document.code_blocks[code_index])
            continue

        if stripped == _REFLIST_TOKEN:
            flush_paragraph()
            flush_list()
            flush_definitions()
            blocks.append(
                _render_references_list(document.ref_entries, link_prefix, image_map, interwiki_map)
            )
            continue

        if line.strip().startswith("{|"):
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
            blocks.append(_render_table(table_lines, link_prefix, image_map, interwiki_map))
            continue

        heading = parse_heading(line)
        if heading is not None:
            flush_paragraph()
            flush_list()
            flush_definitions()
            level, heading_text = heading
            body = _render_inline(heading_text, link_prefix, image_map, interwiki_map)
            blocks.append(f"<h{level}>{body}</h{level}>")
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
    html = _substitute_tokens("\n".join(blocks), document, link_prefix, image_map, interwiki_map)
    if document.ref_entries and not document.marker_seen:
        references = _render_references_list(
            document.ref_entries, link_prefix, image_map, interwiki_map
        )
        if html:
            html = f"{html}\n<h2>References</h2>\n{references}"
        else:
            html = f"<h2>References</h2>\n{references}"
    return html


def _prepare_document(text: str) -> _PreparedDocument:
    """Extract highlighted code blocks and references into opaque tokens.

    Code is extracted first so ``<ref>`` text inside a highlighted block is never
    collected as a citation. Reference collection then scans the whole expanded
    document, which is why references transcluded from templates are included.
    """
    code_blocks: list[str] = []
    text = _extract_code_blocks(text, code_blocks)
    text, entries, token_numbers, marker_seen = _collect_references(text)
    return _PreparedDocument(
        text=text,
        code_blocks=tuple(code_blocks),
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
    quote: str | None = None
    while cursor < len(text):
        char = text[cursor]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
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


def _extract_code_blocks(text: str, blocks: list[str]) -> str:
    """Replace ``syntaxhighlight``/``source`` elements with rendered-code tokens."""
    output: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "<":
            tag = _start_tag_at(text, index)
            if tag is not None:
                name, attributes, self_closing, end = tag
                if name in _SYNTAX_HIGHLIGHT_TAGS:
                    if self_closing:
                        token = len(blocks)
                        blocks.append(_render_code_block("", attributes))
                        output.append(f"\x00CODE{token}\x00")
                        index = end
                        continue
                    closing = _find_closing_tag(text, end, name)
                    if closing is None:
                        output.append(text[index:end])
                        index = end
                        continue
                    token = len(blocks)
                    blocks.append(_render_code_block(text[end : closing[0]], attributes))
                    output.append(f"\x00CODE{token}\x00")
                    index = closing[1]
                    continue
        output.append(text[index])
        index += 1
    return "".join(output)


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
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Render the numbered references list shown at a ``references`` marker."""
    items: list[str] = []
    for number, content in enumerate(entries, start=1):
        rendered = _render_inline(content, link_prefix, image_map, interwiki_map) if content else ""
        items.append(
            f'<li id="cite_note-{number}"><span class="reference-text">{rendered}</span></li>'
        )
    return f'<ol class="references">{"".join(items)}</ol>'


def _substitute_tokens(
    html: str,
    document: _PreparedDocument,
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Replace reference, references-marker and code tokens with rendered HTML."""

    def replace(match: re.Match[str]) -> str:
        if match.group(1) is not None:
            number = document.token_numbers[int(match.group(1))]
            return _render_reference_sup(number)
        if match.group(2) is not None:
            return document.code_blocks[int(match.group(2))]
        return _render_references_list(document.ref_entries, link_prefix, image_map, interwiki_map)

    return _TOKEN_RE.sub(replace, html)


def _render_table(
    lines: list[str],
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Render a minimal ``{| ... |}`` table, including nested tables.

    Supports ``|-`` rows, ``!`` header and ``|`` data cells split by ``!!``/``||``,
    ``|+`` captions, ``class``/``id`` attributes, and nested ``{| ... |}`` blocks
    inside the current cell.
    """
    rows: list[list[tuple[str, str | None, str]]] = []
    caption: str | None = None
    table_class: str | None = None
    table_id: str | None = None
    nested_tables: list[str] = []
    current: list[tuple[str, str | None, str]] | None = None
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        position = index
        index += 1
        if stripped.startswith("{|"):
            if position == 0:
                table_class, table_id = _table_attributes(stripped[2:])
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
                current.append(("td", None, ""))
            kind, cell_class, text = current[-1]
            token = f"\x00TABLE{len(nested_tables)}\x00"
            current[-1] = (kind, cell_class, f"{text} {token}".strip())
            nested_tables.append(_render_table(block, link_prefix, image_map, interwiki_map))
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
            kind, cell_class, text = current[-1]
            current[-1] = (kind, cell_class, f"{text} {stripped}".strip())

    attributes = []
    if table_class:
        attributes.append(f'class="{escape(table_class)}"')
    if table_id:
        attributes.append(f'id="{escape(table_id)}"')
    opening = f"<table {' '.join(attributes)}>" if attributes else "<table>"
    parts = [opening]
    if caption:
        parts.append(
            f"<caption>{_render_inline(caption, link_prefix, image_map, interwiki_map)}</caption>"
        )
    for row in rows:
        if not row:
            continue
        parts.append("<tr>")
        for kind, cell_class, text in row:
            rendered = _render_inline(text, link_prefix, image_map, interwiki_map)
            for nested_index, nested_html in enumerate(nested_tables):
                rendered = rendered.replace(f"\x00TABLE{nested_index}\x00", nested_html)
            attribute = f' class="{escape(cell_class)}"' if cell_class else ""
            parts.append(f"<{kind}{attribute}>{rendered}</{kind}>")
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def _table_attributes(fragment: str) -> tuple[str | None, str | None]:
    """Return ``(class, id)`` from a table attribute fragment."""
    return _class_attribute(fragment), _id_attribute(fragment)


def _id_attribute(fragment: str) -> str | None:
    """Return the value of an ``id="..."`` fragment, if present."""
    match = re.search(r"\bid\s*=\s*[\"']([^\"']*)[\"']", fragment, re.IGNORECASE)
    return match.group(1) if match is not None else None


def _class_attribute(fragment: str) -> str | None:
    """Return the escaped-ready value of a ``class="..."`` fragment, if present."""
    match = re.search(r"class\s*=\s*[\"']([^\"']*)[\"']", fragment, re.IGNORECASE)
    return match.group(1) if match is not None else None


def _split_cell(part: str, kind: str) -> tuple[str, str | None, str]:
    """Split ``class="x" | content`` cell attributes from the cell text."""
    left, separator, right = part.partition("|")
    if separator and "=" in left and len(left) < 200:
        return kind, _class_attribute(left), right.strip()
    return kind, None, part.strip()


def _render_definitions(
    lines: list[tuple[str, str]],
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Render consecutive ``;``/``:`` lines as a definition list."""
    parts = ["<dl>"]
    for mark, text in lines:
        if mark == ";":
            term, separator, definition = text.partition(":")
            parts.append(
                f"<dt>{_render_inline(term.strip(), link_prefix, image_map, interwiki_map)}</dt>"
            )
            if separator:
                parts.append(
                    "<dd>"
                    f"{_render_inline(definition.strip(), link_prefix, image_map, interwiki_map)}"
                    "</dd>"
                )
        else:
            parts.append(
                f"<dd>{_render_inline(text.strip(), link_prefix, image_map, interwiki_map)}</dd>"
            )
    parts.append("</dl>")
    return "".join(parts)


def _render_list(
    lines: list[tuple[str, str]],
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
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
    return "".join(
        _render_list_block(block, link_prefix, image_map, interwiki_map) for block in roots
    )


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


def _render_list_block(
    block: _ListBlock,
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Render one list block and its nested children."""
    items = "".join(
        f"<li>{_render_inline(item.text, link_prefix, image_map, interwiki_map)}"
        f"{_render_list_block(item.children, link_prefix, image_map, interwiki_map) if item.children else ''}</li>"
        for item in block.items
    )
    return f"<{block.kind}>{items}</{block.kind}>"


def _render_inline(
    text: str,
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Render inline internal/external links and emphasis, escaping other text."""
    parts: list[str] = []
    cursor = 0
    for match in _INLINE_LINK_RE.finditer(text):
        parts.append(_render_emphasis(text[cursor : match.start()]))
        if match.group("url") is not None:
            parts.append(_render_external_link(match))
        else:
            parts.append(_render_link(match, link_prefix, image_map, interwiki_map))
        cursor = match.end()
    parts.append(_render_emphasis(text[cursor:]))
    return "".join(parts)


def _render_image(image_url: str, filename: str, caption: str | None) -> str:
    """Render a mapped file as an image, with optional thumbnail sizing."""
    thumbnail, width, caption_text = _file_parameters(caption)
    alt = caption_text or filename
    width_attribute = f' width="{width}"' if width else ""
    image = f'<img src="{escape(image_url)}" alt="{escape(alt)}"{width_attribute}>'
    if thumbnail:
        figcaption = (
            f"<figcaption>{_render_emphasis(caption_text)}</figcaption>" if caption_text else ""
        )
        return f"<figure>{image}{figcaption}</figure>"
    return image


def _file_parameters(caption: str | None) -> tuple[bool, str | None, str | None]:
    """Return ``(thumbnail, width, caption_text)`` from file-link parameters."""
    if not caption:
        return False, None, None
    thumbnail = False
    width: str | None = None
    caption_text: str | None = None
    options = {
        "frame",
        "frameless",
        "border",
        "left",
        "right",
        "center",
        "none",
        "upright",
    }
    for part in caption.split("|"):
        value = part.strip()
        if not value:
            continue
        lowered = value.casefold()
        if lowered in {"thumb", "thumbnail"}:
            thumbnail = True
        elif re.fullmatch(r"\d+px", lowered):
            width = lowered[:-2]
        elif lowered in options or re.fullmatch(r"upright=\d+", lowered):
            continue
        else:
            caption_text = value
    return thumbnail, width, caption_text


def render_wiki_link(
    raw_target: str,
    caption: str | None,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
) -> str:
    """Render one wiki link (``[[Target|caption]]``) to HTML.

    A target whose prefix (compared case-insensitively) appears in
    ``interwiki_map`` becomes an external link. The map value is an absolute URL
    template containing ``$1``; the target is URL-quoted into that placeholder. An
    unknown prefix keeps the ordinary internal-link behaviour.
    """
    images = image_map or {}
    interwikis = interwiki_map or {}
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
                return _render_image(image_url, filename, caption)
            href = f"{link_prefix}{quote(target.replace(' ', '_'), safe='')}"
            return f'<a class="file" href="{escape(href)}">{_render_emphasis(filename)}</a>'
    label = (caption if caption is not None else target).strip() or target or raw_target
    if not target:
        return _render_emphasis(label)
    href = f"{link_prefix}{quote(target.replace(' ', '_'), safe='')}"
    return f'<a href="{escape(href)}">{_render_emphasis(label)}</a>'


def _render_link(
    match: re.Match[str],
    link_prefix: str,
    image_map: Mapping[str, str],
    interwiki_map: Mapping[str, str],
) -> str:
    """Render one internal or interwiki link from a regex match."""
    return render_wiki_link(
        match.group("target"),
        match.group("label"),
        link_prefix=link_prefix,
        image_map=image_map,
        interwiki_map=interwiki_map,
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
