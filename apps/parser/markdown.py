"""Native Markdown rendering for Djanki pages.

Djanki's native content language is Markdown (CommonMark, with wiki links and the
template/parser-function preprocessor). Wikitext remains available for MediaWiki
compatibility imports and pages that explicitly use the ``wikitext`` content model.

Raw HTML is disabled in the Markdown parser, so source HTML is escaped. Wiki links
and CJK emphasis are transformed only inside text tokens after parsing, so code
spans and fenced code blocks keep their literal content and no placeholder can
collide with the document.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Set

from markdown_it import MarkdownIt
from markdown_it.token import Token

from apps.parser.render import render_wiki_link

_TOKEN_RE = re.compile(
    r"\[\[(?P<target>[^\[\]|]+)(?:\|(?P<label>[^\[\]]*))?\]\]"
    r"|\*\*(?P<strong>[^\n]+?)\*\*"
    r"|(?<!\*)\*(?P<em>[^\n*]+?)\*(?!\*)"
)
_CJK_RE = re.compile(r"[　-〿㐀-䶿一-鿿＀-￯]")

_MARKDOWN = MarkdownIt("commonmark", {"html": False, "linkify": False})
# GFM tables are part of the native Markdown surface readers expect; the
# CommonMark preset leaves the rule off, which used to print pipe rows as
# literal paragraphs.
_MARKDOWN.enable("table")


def render_markdown(
    text: str,
    *,
    link_prefix: str = "/wiki/",
    image_map: Mapping[str, str] | None = None,
    interwiki_map: Mapping[str, str] | None = None,
    existing_titles: Set[str] | None = None,
    thumbnail_map: Mapping[str, Mapping[str, str]] | None = None,
    media_map: Mapping[str, str] | None = None,
) -> str:
    """Render native Markdown to HTML with wiki links and CJK-safe emphasis.

    ``existing_titles`` and ``interwiki_map`` mean the same as in the wikitext
    renderer: a wiki link absent from the set gets ``class="new"`` (the red
    link), and a known interwiki prefix becomes an external link.
    """
    images = image_map or {}
    thumbnails = thumbnail_map or {}
    media = media_map or {}
    tokens = _MARKDOWN.parse(text)
    for token in tokens:
        if token.type == "inline" and token.children:
            transformed: list[Token] = []
            for child in token.children:
                if child.type == "text":
                    transformed.extend(
                        _transform_text(
                            child.content,
                            link_prefix=link_prefix,
                            images=images,
                            interwikis=interwiki_map or {},
                            existing_titles=existing_titles,
                            thumbnails=thumbnails,
                            media=media,
                            allow_emphasis=True,
                        )
                    )
                else:
                    transformed.append(child)
            token.children = transformed
    return _MARKDOWN.renderer.render(tokens, _MARKDOWN.options, {})


def _transform_text(
    content: str,
    *,
    link_prefix: str,
    images: Mapping[str, str],
    interwikis: Mapping[str, str],
    existing_titles: Set[str] | None,
    thumbnails: Mapping[str, Mapping[str, str]],
    media: Mapping[str, str],
    allow_emphasis: bool,
) -> list[Token]:
    """Turn literal text into text/html_inline tokens for wiki links and CJK emphasis."""
    tokens: list[Token] = []
    position = 0
    for match in _TOKEN_RE.finditer(content):
        _append_text(tokens, content[position : match.start()])
        if match.group("target") is not None:
            _append_html(
                tokens,
                render_wiki_link(
                    match.group("target"),
                    match.group("label"),
                    link_prefix=link_prefix,
                    image_map=images,
                    interwiki_map=interwikis,
                    existing_titles=existing_titles,
                    thumbnail_map=thumbnails,
                    media_map=media,
                ),
            )
        elif allow_emphasis:
            inner = match.group("strong") or match.group("em")
            if inner is not None and _CJK_RE.search(inner):
                inner_tokens = _transform_text(
                    inner,
                    link_prefix=link_prefix,
                    images=images,
                    interwikis=interwikis,
                    existing_titles=existing_titles,
                    thumbnails=thumbnails,
                    media=media,
                    allow_emphasis=False,
                )
                wrapper = Token("inline", "", 0)
                wrapper.children = inner_tokens
                inner_html = _MARKDOWN.renderer.render([wrapper], _MARKDOWN.options, {})
                tag = "strong" if match.group("strong") is not None else "em"
                _append_html(tokens, f"<{tag}>{inner_html}</{tag}>")
            else:
                _append_text(tokens, match.group(0))
        else:
            _append_text(tokens, match.group(0))
        position = match.end()
    _append_text(tokens, content[position:])
    return tokens


def _append_text(tokens: list[Token], value: str) -> None:
    """Append a literal text token when the segment is non-empty."""
    if value:
        token = Token("text", "", 0)
        token.content = value
        tokens.append(token)


def _append_html(tokens: list[Token], value: str) -> None:
    """Append a raw generated HTML token."""
    if value:
        token = Token("html_inline", "", 0)
        token.content = value
        tokens.append(token)


__all__ = ["render_markdown"]
