"""Safe highlighting of search query terms in plain-text results."""

from __future__ import annotations

import re
import string

from django.utils.html import escape

HIGHLIGHT_MIN_TERM_LENGTH = 2
"""Shortest query token that is worth marking; single characters stay unmarked."""

HIGHLIGHT_MAX_TERM_LENGTH = 64
"""Longest query token considered for marking; longer tokens are truncated."""

HIGHLIGHT_MAX_TERMS = 8
"""Maximum number of distinct query terms marked in one result."""

HIGHLIGHT_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "to",
        "was",
        "were",
        "with",
    }
)
"""Common English words that would otherwise mark almost every result."""


def highlight_terms(query: str) -> list[str]:
    """Return the de-duplicated query terms that should be marked.

    Terms are whitespace-split from ``query``, stripped of surrounding ASCII
    punctuation, and then filtered by length, stopword and count limits. The
    result keeps the query's spelling but compares case-insensitively, so
    ``Lighthouse lighthouse`` yields a single ``Lighthouse`` term.
    """
    terms: list[str] = []
    seen: set[str] = set()
    for raw in query.split():
        term = raw.strip(string.punctuation)
        if len(term) < HIGHLIGHT_MIN_TERM_LENGTH:
            continue
        if term.casefold() in HIGHLIGHT_STOPWORDS:
            continue
        folded = term.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        terms.append(term[:HIGHLIGHT_MAX_TERM_LENGTH])
        if len(terms) >= HIGHLIGHT_MAX_TERMS:
            break
    return terms


def highlight(text: str, query: str) -> str:
    """Escape ``text`` and wrap case-insensitive query-term matches in ``<mark>``.

    The returned string is HTML and is safe to render with ``|safe`` only because
    every piece of source text is escaped first: content can never introduce
    tags or attributes, and the only markup the helper adds is ``<mark>`` around
    a matched term. An empty or unhelpful query returns the escaped text
    unchanged.
    """
    if not text:
        return ""
    terms = highlight_terms(query)
    if not terms:
        return escape(text)
    pattern = re.compile(
        "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True)),
        re.IGNORECASE,
    )
    parts: list[str] = []
    position = 0
    for match in pattern.finditer(text):
        parts.append(escape(text[position : match.start()]))
        parts.append(f"<mark>{escape(match.group(0))}</mark>")
        position = match.end()
    parts.append(escape(text[position:]))
    return "".join(parts)
