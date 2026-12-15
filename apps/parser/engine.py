"""The first wikitext engine: redirect, link and template-target extraction.

The engine is deliberately minimal — it implements the ``WikitextParser`` boundary
defined by ``apps.core.services.parser`` and covers the facts core needs today
(redirect and transclusion target detection). Full grammar parsing is tracked in
``docs/todo.md`` and plugs in behind the same interface.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from markdown_it import MarkdownIt

from apps.core.namespaces import namespace_name
from apps.core.services.parser import ParsedMarkdown, ParsedWikitext
from apps.parser.markdown import render_markdown
from apps.parser.render import parse_heading, render_wikitext_html

# MediaWiki accepts #REDIRECT (any case, optional colon) and the Chinese alias
# #重定向; the directive must be the first thing in the document.
_REDIRECT_RE = re.compile(
    r"^\s*#(?:REDIRECT|重定向)\s*:?\s*\[\[(?P<target>[^\]\[]+)\]\]", re.IGNORECASE
)
_LINK_RE = re.compile(r"\[\[(?P<target>[^\]\[\|]+)(?:\|[^\]\[]*)?\]\]")
_MARKDOWN_WIKILINK_RE = re.compile(r"\[\[(?P<target>[^\[\]|]+)(?:\|[^\[\]]*)?\]\]")
_MARKDOWN_IT = MarkdownIt("commonmark", {"html": False, "linkify": False})


class RegexWikitextParser:
    """A regex-based parser satisfying the core ``WikitextParser`` boundary."""

    def parse(self, wikitext: str) -> ParsedWikitext:
        """Extract redirect, wiki link and template targets from ``wikitext``."""
        redirect_match = _REDIRECT_RE.match(wikitext or "")
        redirect_target: str | None = None
        if redirect_match is not None:
            redirect_target = redirect_match.group("target").strip()
            if not redirect_target:
                redirect_target = None

        link_targets: list[str] = []
        for match in _LINK_RE.finditer(wikitext or ""):
            target = match.group("target").strip()
            if target:
                link_targets.append(target)

        template_targets = _template_targets(wikitext or "")

        return ParsedWikitext(
            redirect_target=redirect_target,
            link_targets=link_targets,
            template_targets=template_targets,
            sections=_section_headings(wikitext or ""),
            categories=_category_targets(wikitext or ""),
            images=_image_targets(wikitext or ""),
            external_links=_external_links(wikitext or ""),
        )

    def parse_markdown(self, markdown: str) -> ParsedMarkdown:
        """Extract wiki links, transclusions and absolute external links."""
        text = markdown or ""
        link_targets = [
            match.group("target").strip()
            for match in _MARKDOWN_WIKILINK_RE.finditer(text)
            if match.group("target").strip()
        ]
        return ParsedMarkdown(
            link_targets=_dedupe(link_targets),
            template_targets=_dedupe(_template_targets(text)),
            external_links=_dedupe(_markdown_external_links(text)),
            images=_dedupe(_image_targets(text)),
        )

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
        """Render ``wikitext`` to escaped HTML through the v1 renderer."""
        return render_wikitext_html(
            wikitext,
            link_prefix=link_prefix,
            image_map=image_map,
            interwiki_map=interwiki_map,
            existing_titles=existing_titles,
            thumbnail_map=thumbnail_map,
            media_map=media_map,
        )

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
        """Render native Markdown to escaped HTML."""
        return render_markdown(
            text,
            link_prefix=link_prefix,
            image_map=image_map,
            interwiki_map=interwiki_map,
            existing_titles=existing_titles,
            thumbnail_map=thumbnail_map,
            media_map=media_map,
        )


def _section_headings(wikitext: str) -> list[str]:
    """Extract heading texts in document order, without the ``=`` marks."""
    headings: list[str] = []
    for line in wikitext.split("\n"):
        parsed = parse_heading(line)
        if parsed is not None:
            headings.append(parsed[1])
    return headings


def _category_targets(wikitext: str) -> list[str]:
    """Extract category link targets, without the registered namespace prefix."""
    name = (namespace_name(14) or "Category").replace("_", " ").casefold()
    return _namespace_link_targets(wikitext, {name})


def _image_targets(wikitext: str) -> list[str]:
    """Extract file link targets, accepting the registered name and ``Image``."""
    name = (namespace_name(6) or "File").replace("_", " ").casefold()
    return _namespace_link_targets(wikitext, {name, "image"})


def _namespace_link_targets(wikitext: str, names: set[str]) -> list[str]:
    """Return targets of ``[[Namespace:Title|...]]`` links for the given prefixes.

    This is a linear scan rather than a backtracking regex, so a malformed or
    hostile document cannot force quadratic work.
    """
    targets: list[str] = []
    index = 0
    while True:
        start = wikitext.find("[[", index)
        if start < 0:
            break
        end = wikitext.find("]]", start + 2)
        if end < 0:
            break
        inner = wikitext[start + 2 : end]
        target = inner.split("|", 1)[0].strip()
        prefix, separator, remainder = target.partition(":")
        if separator and prefix.strip().replace("_", " ").casefold() in names:
            value = remainder.strip()
            if value:
                targets.append(value)
        index = end + 2
    return targets


def _template_targets(wikitext: str) -> list[str]:
    """Extract template names from balanced invocations, including nested arguments."""
    targets: list[str] = []
    index = 0
    while index < len(wikitext) - 1:
        if wikitext.startswith("{{{", index):
            index += 3
            continue
        if not wikitext.startswith("{{", index):
            index += 1
            continue

        end = _find_template_end(wikitext, index)
        if end is not None:
            body = wikitext[index + 2 : end - 2]
            target = body.split("|", 1)[0].strip()
            if target:
                targets.append(target)
        index += 2
    return targets


def _find_template_end(wikitext: str, start: int) -> int | None:
    """Return the offset after a balanced template, or ``None`` if it is incomplete."""
    stack = ["template"]
    index = start + 2
    while index < len(wikitext):
        if wikitext.startswith("{{{", index):
            stack.append("parameter")
            index += 3
        elif wikitext.startswith("{{", index):
            stack.append("template")
            index += 2
        elif wikitext.startswith("}}}", index):
            if stack[-1] == "parameter":
                stack.pop()
                index += 3
            elif stack[-1] == "template":
                stack.pop()
                index += 2
            else:
                index += 1
        elif wikitext.startswith("}}", index):
            if stack[-1] == "template":
                stack.pop()
                index += 2
            else:
                index += 1
        else:
            index += 1
        if not stack:
            return index
    return None


def _external_links(wikitext: str) -> list[str]:
    """Return absolute http(s) URLs from ``[url label]`` syntax in document order."""
    links: list[str] = []
    index = 0
    while True:
        start = wikitext.find("[", index)
        if start < 0:
            break
        if wikitext.startswith("[[", start):
            index = start + 2
            continue
        if not wikitext.startswith(("http://", "https://"), start + 1):
            index = start + 1
            continue
        end = wikitext.find("]", start + 1)
        if end < 0:
            break
        url = wikitext[start + 1 : end].split(None, 1)[0]
        if _is_absolute_http(url):
            links.append(url)
        index = end + 1
    return _dedupe(links)


def _markdown_external_links(markdown: str) -> list[str]:
    """Return absolute http(s) URLs from inline links and autolinks."""
    links: list[str] = []
    for token in _MARKDOWN_IT.parse(markdown):
        if token.type != "inline" or not token.children:
            continue
        for child in token.children:
            if child.type != "link_open":
                continue
            href = dict(child.attrs or {}).get("href")
            if isinstance(href, str) and _is_absolute_http(href):
                links.append(href)
    return links


def _is_absolute_http(url: str) -> bool:
    """Return whether ``url`` is a well-formed absolute http(s) URL."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _dedupe(values: list[str]) -> list[str]:
    """Return values in document order with duplicates removed."""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result
