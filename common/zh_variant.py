"""Chinese language-variant normalization and render-time conversion.

MediaWiki wikis that use Chinese expose several variants of the same language:
Simplified (``zh-hans``), Traditional (``zh-hant``) and regional forms such as
``zh-cn``, ``zh-tw``, ``zh-hk`` and ``zh-mo``. This module is the language-neutral
helper layer for Djanki:

* :func:`normalize_variant` accepts every standard Chinese i18n/MediaWiki code,
  including the script-qualified ``zh-hant-hk``/``zh-hant-mo``/``zh-hant-tw``
  forms and unknown ``zh-*`` tags, and maps them to a supported variant or to
  ``None`` for a non-Chinese language.
* :func:`convert_text` converts plain text with ``zhconv``.
* :func:`convert_markup` understands MediaWiki's ``-{...}-`` conversion markup:
  bare conversion, variant selection, hidden ``H`` rules and ``A`` rule
  application. It protects link targets, template names, URLs, HTML tags and
  code so conversion never rewrites a destination or attribute.
* :func:`convert_html` converts only HTML text nodes and leaves tags, attributes,
  entities, whitespace and protected elements untouched.

The module imports no Django model. Django settings are read lazily so it can be
used from ``common`` code and unit tests without apps.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cycle keeps runtime light
    from django.http import HttpRequest

logger = logging.getLogger("djanki.zh_variant")

ZH_VARIANTS: tuple[str, ...] = (
    "zh",
    "zh-hans",
    "zh-hant",
    "zh-cn",
    "zh-sg",
    "zh-my",
    "zh-tw",
    "zh-hk",
    "zh-mo",
    "zh-hant-hk",
    "zh-hant-mo",
    "zh-hant-tw",
)
"""Every Chinese variant code this module normalizes.

``zh`` is the generic tag; it converts as Simplified Chinese, matching the
site's primary Chinese catalogue. The list intentionally includes the
script-qualified regional tags MediaWiki accepts even though only the shorter
regional codes are advertised in ``settings.LANGUAGES``.
"""

_SCRIPT_BY_VARIANT: dict[str, str] = {
    "zh": "zh-hans",
    "zh-hans": "zh-hans",
    "zh-hant": "zh-hant",
    "zh-cn": "zh-hans",
    "zh-sg": "zh-hans",
    "zh-my": "zh-hans",
    "zh-tw": "zh-hant",
    "zh-hk": "zh-hant",
    "zh-mo": "zh-hant",
    "zh-hant-hk": "zh-hant",
    "zh-hant-mo": "zh-hant",
    "zh-hant-tw": "zh-hant",
}

_ZHCONV_BY_VARIANT: dict[str, str] = {
    "zh": "zh-hans",
    "zh-hans": "zh-hans",
    "zh-hant": "zh-hant",
    "zh-cn": "zh-cn",
    "zh-sg": "zh-sg",
    # zhconv has no Malaysia/Macau tables; their closest supported neighbours
    # share the same script and most vocabulary.
    "zh-my": "zh-sg",
    "zh-tw": "zh-tw",
    "zh-hk": "zh-hk",
    "zh-mo": "zh-hk",
    "zh-hant-hk": "zh-hk",
    "zh-hant-mo": "zh-hk",
    "zh-hant-tw": "zh-tw",
}

_HANS_REGIONS = frozenset({"cn", "sg", "my"})
_HANT_REGIONS = frozenset({"tw", "hk", "mo"})
_ZH_CODE_RE = re.compile(r"^zh(?:-[a-z0-9]+)*$")
_ZH_RULE_KEY_RE = re.compile(r"^zh(?:-[a-z0-9]+)*$", re.IGNORECASE)
_SELECTION_KEY_RE = re.compile(r"(?:^|;)\s*zh(?:-[a-z0-9]+)*\s*:", re.IGNORECASE)

_VARIANT_LABELS: dict[str, str] = {
    "zh": "中文",
    "zh-hans": "简体中文",
    "zh-hant": "繁體中文",
    "zh-cn": "大陆简体",
    "zh-sg": "新加坡简体",
    "zh-my": "马来西亚简体",
    "zh-tw": "台灣正體",
    "zh-hk": "香港繁體",
    "zh-mo": "澳門繁體",
    "zh-hant-hk": "香港繁體",
    "zh-hant-mo": "澳門繁體",
    "zh-hant-tw": "台灣正體",
}

_RAW_HTML_TAGS = frozenset({"script", "style", "pre", "code", "kbd", "samp", "textarea", "nowiki"})
"""Source/HTML elements whose text must never be converted."""

_HTML_SKIP_TAGS = _RAW_HTML_TAGS - {"nowiki"}
"""HTML elements whose text nodes are skipped (``nowiki`` is wikitext-only)."""

_VOID_HTML_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

_NON_TEXT_NAMESPACES = frozenset(
    {"category", "file", "image", "media", "分类", "分類", "文件", "档案", "檔案"}
)
"""Wikitext namespaces whose unlabelled links are invisible or media-only."""

_MAX_NESTING = 8
"""Recursion guard for nested ``-{...}-``/link captions."""

_MAX_RULE_PASSES = 16
"""Bound for rule fixed-point application; cycles stop earlier."""

_RE_TAG_NAME = re.compile(r"<\s*/?\s*([A-Za-z][A-Za-z0-9:-]*)")
_RE_TRANSLATE_NO = re.compile(
    r"""\btranslate\s*=\s*(?:"no"|'no'|no)(?=\s|/?>)""",
    re.IGNORECASE,
)
_RE_CLASS_ATTR = re.compile(
    r"""\bclass\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
    re.IGNORECASE,
)
_RE_ATTRIBUTE_HEAD = re.compile(r"^(?:class|id|style)\s*=\s*", re.IGNORECASE)
_RE_REFERENCE_DEFINITION = re.compile(r"^\[[^\]\n]+\]:\s*\S+")
_RE_BARE_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)
_RE_EXTERNAL_OPEN = re.compile(r"\[https?://", re.IGNORECASE)
_RE_FENCE_OPEN = re.compile(r"^(`{3,}|~{3,})(.*)$")


def normalize_variant(code: str | None) -> str | None:
    """Return the canonical Chinese variant for ``code``, or ``None``.

    The input is lower-cased and underscores become hyphens. Known codes are
    returned unchanged; unknown ``zh-*`` tags fall back by script or region (for
    example ``zh-hant-cn`` is Traditional by its script, ``zh-xx`` defaults to
    Simplified); anything that is not Chinese returns ``None`` so callers treat
    it as a no-op.
    """
    if code is None:
        return None
    normalized = str(code).strip().lower().replace("_", "-")
    if not normalized:
        return None
    if normalized in _SCRIPT_BY_VARIANT:
        return normalized
    if not _ZH_CODE_RE.match(normalized):
        return None
    parts = normalized.split("-")[1:]
    # An explicit script subtag wins over any region subtag.
    if "hant" in parts:
        return "zh-hant"
    if "hans" in parts:
        return "zh-hans"
    if any(part in _HANT_REGIONS for part in parts):
        return "zh-hant"
    if any(part in _HANS_REGIONS for part in parts):
        return "zh-hans"
    # ``zh`` itself and unknown ``zh-*`` tags use the site's primary Chinese
    # script. This is the same default MediaWiki applies for a bare ``zh``.
    return "zh-hans"


def script_language_for(variant: str | None) -> str | None:
    """Return ``zh-hans``/``zh-hant`` for a variant, or ``None`` for non-Chinese."""
    normalized = normalize_variant(variant)
    if normalized is None:
        return None
    return _SCRIPT_BY_VARIANT[normalized]


def zhconv_code_for(variant: str | None) -> str | None:
    """Return the ``zhconv`` conversion code closest to ``variant``.

    ``zhconv`` knows ``zh-hans``, ``zh-hant``, ``zh-cn``, ``zh-sg``, ``zh-tw``
    and ``zh-hk``. Regional codes it does not know map to their closest
    neighbour (``zh-my`` -> ``zh-sg``, ``zh-mo`` -> ``zh-hk``).
    """
    normalized = normalize_variant(variant)
    if normalized is None:
        return None
    return _ZHCONV_BY_VARIANT.get(normalized, _SCRIPT_BY_VARIANT[normalized])


def variant_label(variant: str | None) -> str:
    """Return the native label for a Chinese variant, or an empty string."""
    normalized = normalize_variant(variant)
    if normalized is None:
        return ""
    return _VARIANT_LABELS.get(normalized, normalized)


def language_options(selected: str | None = None) -> list[dict[str, object]]:
    """Return footer/preference language options with a selected marker.

    Labels come from ``settings.LANGUAGES`` so the English label is translated
    while the Chinese options keep their native names. ``selected`` may be the
    regional content variant (``zh-tw``) or an active Django language (``en``).
    """
    from django.conf import settings

    normalized = normalize_variant(selected)
    active = normalized or (str(selected).strip().lower() if selected else "en")
    codes = [str(code) for code, _label in settings.LANGUAGES]
    selected_code = active if active in codes else ""
    if not selected_code:
        base = active.split("-", 1)[0]
        selected_code = base if base in codes else ""
    if not selected_code:
        script = script_language_for(active)
        selected_code = script if script in codes else ""
    options: list[dict[str, object]] = []
    for code, label in settings.LANGUAGES:
        try:
            text = str(label)
        except Exception:  # pragma: no cover - defensive for exotic lazy labels
            text = code
        options.append({"code": code, "label": text, "selected": code == selected_code})
    return options


def variant_for_request(request: "HttpRequest | None") -> str | None:
    """Return the content variant selected for ``request``, or ``None``.

    Resolution order is the middleware cache, the signed-in preference copied to
    the session, Django's language cookie, then the active translation language.
    Non-Chinese requests return ``None`` so every conversion helper is a no-op.
    """
    if request is None:
        return None
    if hasattr(request, "zh_variant"):
        return normalize_variant(getattr(request, "zh_variant"))

    candidate: str | None = None
    session = getattr(request, "session", None)
    if session is not None:
        try:
            raw = session.get("_language")
        except Exception:  # pragma: no cover - session backend failure
            raw = None
        if isinstance(raw, str) and raw:
            candidate = raw
    if not candidate:
        from django.conf import settings

        cookies = getattr(request, "COOKIES", None) or {}
        raw = cookies.get(settings.LANGUAGE_COOKIE_NAME)
        if isinstance(raw, str) and raw:
            candidate = raw
    if not candidate:
        from django.utils import translation

        candidate = translation.get_language()
    return normalize_variant(candidate)


@lru_cache(maxsize=1)
def _zhconv_module() -> ModuleType | None:
    """Import ``zhconv`` once, returning ``None`` when the optional package is absent."""
    try:
        import zhconv
    except ImportError:  # pragma: no cover - dependency is declared in pyproject
        logger.warning("zhconv is not installed; Chinese variant conversion is disabled")
        return None
    return zhconv


def convert_text(text: str, variant: str | None) -> str:
    """Convert plain ``text`` to ``variant``, never raising on converter errors.

    Non-Chinese variants and a missing ``zhconv`` return the original text. The
    conversion is idempotent for a fixed target variant.
    """
    if not isinstance(text, str) or not text:
        return text
    code = zhconv_code_for(variant)
    if code is None:
        return text
    module = _zhconv_module()
    if module is None:
        return text
    try:
        converted = module.convert(text, code)
    except Exception:  # pragma: no cover - defensive against converter bugs
        logger.exception("zhconv failed to convert text to %s", code)
        return text
    return converted if isinstance(converted, str) else text


@dataclass(frozen=True, slots=True)
class _RuleGroup:
    """One ``-{H|...}-``/``-{A|...}-`` rule group.

    ``codes`` maps variant codes to the equivalent term; ``default`` holds a
    keyless term when the rule supplied one.
    """

    codes: dict[str, str]
    default: str | None = None


@dataclass(frozen=True, slots=True)
class _Construct:
    """One protected or convertible construct found while scanning source text."""

    kind: str
    end: int
    raw: str


def convert_markup(text: str, variant: str | None) -> str:
    """Convert page source containing MediaWiki ``-{...}-`` markup.

    The pass is deliberately conservative: variant-selection bodies, bare
    conversion text, link captions and visible prose are converted, while link
    targets, template invocations, URLs, HTML tags, attributes and code stay
    byte-for-byte unchanged.
    """
    if not isinstance(text, str) or not text:
        return text
    normalized = normalize_variant(variant)
    if normalized is None:
        return text
    stripped, rules = _extract_rules(text)
    return _convert_segment(stripped, normalized, rules, 0)


def convert_html(html: str, variant: str | None) -> str:
    """Convert only HTML text nodes to ``variant``.

    Tags, attribute values, entities and whitespace are copied verbatim. Text
    inside ``script``, ``style``, ``pre``, ``code``, ``kbd``, ``samp`` and
    ``textarea``, and inside elements marked ``translate="no"`` or
    ``class="… no-convert …"``, is left alone. The operation is idempotent.
    """
    if not isinstance(html, str) or not html:
        return html
    if normalize_variant(variant) is None:
        return html

    output: list[str] = []
    stack: list[tuple[str, bool]] = []
    index = 0
    length = len(html)
    while index < length:
        char = html[index]
        if char == "<":
            construct = _html_tag_at(html, index)
            if construct is not None:
                end, raw, tag, closing, self_closing = construct
                output.append(raw)
                if closing:
                    _pop_html_tag(stack, tag)
                elif not self_closing and tag not in _VOID_HTML_TAGS:
                    skip = _html_tag_skips(raw, tag)
                    parent_skip = stack[-1][1] if stack else False
                    stack.append((tag, parent_skip or skip))
                index = end
                continue
        next_index = html.find("<", index + 1)
        if next_index < 0:
            next_index = length
        chunk = html[index:next_index]
        output.append(chunk if (stack and stack[-1][1]) else convert_text(chunk, variant))
        index = next_index
    return "".join(output)


# ---------------------------------------------------------------------------
# HTML helpers


def _html_tag_at(html: str, start: int) -> tuple[int, str, str, bool, bool] | None:
    """Parse one HTML tag/comment at ``start``.

    Returns ``(end, raw, tag_name, closing, self_closing)`` or ``None`` when the
    ``<`` is ordinary text.
    """
    if html.startswith("<!--", start):
        end = html.find("-->", start + 4)
        return (
            (len(html), html[start:], "!--", False, True)
            if end < 0
            else (
                end + 3,
                html[start : end + 3],
                "!--",
                False,
                True,
            )
        )
    if html.startswith("<!", start) or html.startswith("<?", start):
        end = html.find(">", start + 2)
        if end < 0:
            return None
        return end + 1, html[start : end + 1], "!", False, True
    if html.startswith("</", start):
        tag_end = _find_tag_end(html, start)
        if tag_end is None:
            return None
        raw = html[start:tag_end]
        match = _RE_TAG_NAME.match(raw)
        return tag_end, raw, (match.group(1).lower() if match else ""), True, False
    if start + 1 < len(html) and (html[start + 1].isalpha()):
        tag_end = _find_tag_end(html, start)
        if tag_end is None:
            return None
        raw = html[start:tag_end]
        match = _RE_TAG_NAME.match(raw)
        tag = match.group(1).lower() if match else ""
        self_closing = raw.rstrip().endswith("/>")
        return tag_end, raw, tag, False, self_closing
    return None


def _find_tag_end(html: str, start: int) -> int | None:
    """Return the offset just past a tag's ``>``, honoring quoted attributes."""
    quote: str | None = None
    index = start + 1
    while index < len(html):
        char = html[index]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == ">":
            return index + 1
        index += 1
    return None


def _html_tag_skips(raw: str, tag: str) -> bool:
    """Return whether an element suppresses conversion for its descendants."""
    if tag in _HTML_SKIP_TAGS:
        return True
    if _RE_TRANSLATE_NO.search(raw):
        return True
    match = _RE_CLASS_ATTR.search(raw)
    if match is not None:
        classes = next((group for group in match.groups() if group is not None), "")
        tokens = {token.casefold() for token in classes.split()}
        return bool(tokens & {"no-convert", "notranslate"})
    return False


def _pop_html_tag(stack: list[tuple[str, bool]], tag: str) -> None:
    """Close ``tag``, popping any malformed unclosed descendants."""
    for position in range(len(stack) - 1, -1, -1):
        if stack[position][0] == tag:
            del stack[position:]
            return


# ---------------------------------------------------------------------------
# Markup helpers


def _extract_rules(text: str) -> tuple[str, list[_RuleGroup]]:
    """Remove hidden/application/title blocks and collect page-scoped rules.

    ``H`` (hidden) and ``A`` (apply) blocks both contribute replacement rules but
    emit nothing. ``T`` is MediaWiki's title-conversion directive; titles are not
    converted by this adapter, so it is suppressed rather than displayed.
    Unknown flags and malformed blocks are copied through unchanged.
    """
    parts: list[str] = []
    rules: list[_RuleGroup] = []
    index = 0
    while index < len(text):
        if text.startswith("-{", index):
            close = text.find("}-", index + 2)
            if close < 0:
                parts.append(text[index:])
                break
            raw = text[index : close + 2]
            body = raw[2:-2]
            flag, rest = _split_flag(body.strip())
            if flag in {"H", "A"}:
                codes, default = _parse_rule_pairs(rest)
                if codes or default:
                    rules.append(_RuleGroup(codes=codes, default=default))
                index = close + 2
                continue
            if flag == "T":
                index = close + 2
                continue
            parts.append(raw)
            index = close + 2
            continue
        construct = _scan_construct(text, index)
        if construct is None:
            parts.append(text[index])
            index += 1
        else:
            parts.append(construct.raw)
            index = construct.end
    return "".join(parts), rules


def _convert_segment(
    text: str,
    variant: str,
    rules: Sequence[_RuleGroup],
    depth: int,
) -> str:
    """Convert one source segment, preserving protected constructs."""
    if depth > _MAX_NESTING:
        return text
    parts: list[str] = []
    plain: list[str] = []

    def flush() -> None:
        if plain:
            parts.append(_convert_plain("".join(plain), variant, rules))
            plain.clear()

    index = 0
    while index < len(text):
        if text.startswith("-{", index):
            close = text.find("}-", index + 2)
            if close < 0:
                flush()
                parts.append(text[index:])
                break
            flush()
            parts.append(_convert_block(text[index + 2 : close], variant, rules, depth))
            index = close + 2
            continue

        construct = _scan_construct(text, index)
        if construct is None:
            plain.append(text[index])
            index += 1
            continue

        flush()
        if construct.kind == "wikilink":
            parts.append(_convert_wikilink(construct.raw, variant, rules, depth))
        elif construct.kind == "external":
            parts.append(_convert_external(construct.raw, variant, rules, depth))
        elif construct.kind == "mdlink":
            parts.append(_convert_markdown_link(construct.raw, variant, rules, depth))
        else:
            parts.append(construct.raw)
        index = construct.end

    flush()
    return "".join(parts)


def _convert_plain(text: str, variant: str, rules: Sequence[_RuleGroup]) -> str:
    """Apply page-scoped rules, then ``zhconv``, to unprotected text."""
    if not text:
        return text
    return convert_text(_apply_rules(text, variant, rules), variant)


def _convert_block(
    body: str,
    variant: str,
    rules: Sequence[_RuleGroup],
    depth: int,
) -> str:
    """Convert the body of one ``-{...}-`` block."""
    stripped = body.strip()
    flag, rest = _split_flag(stripped)
    if flag in {"H", "A", "T"}:
        return ""
    if flag is not None:
        # Unknown flag: keep the original block so no content is lost.
        return f"-{{{body}}}-"
    if _SELECTION_KEY_RE.search(body):
        selected = _select_variant_text(body, variant)
        if selected is None:
            return f"-{{{body}}}-"
        return _convert_segment(selected, variant, rules, depth + 1)
    return _convert_segment(body, variant, rules, depth + 1)


def _split_flag(body: str) -> tuple[str | None, str]:
    """Split an optional single-letter rule flag (``H|``, ``A|``, ``T|``)."""
    if len(body) >= 2 and body[1] == "|" and body[0].isalpha():
        return body[0].upper(), body[2:]
    return None, body


def _parse_rule_pairs(body: str) -> tuple[dict[str, str], str | None]:
    """Parse ``zh-hans:term;zh-hant:term`` rule pairs.

    Returns the variant-to-term map and an optional keyless default term.
    """
    codes: dict[str, str] = {}
    defaults: list[str] = []
    for segment in _split_unescaped(body, ";"):
        segment = segment.strip()
        if not segment:
            continue
        key, separator, value = segment.partition(":")
        if separator and _ZH_RULE_KEY_RE.match(key.strip()):
            normalized = normalize_variant(key.strip())
            term = value.strip()
            if normalized is not None and term:
                codes.setdefault(normalized, term)
        else:
            defaults.append(segment)
    return codes, (";".join(defaults) if defaults else None)


def _select_variant_text(body: str, variant: str) -> str | None:
    """Choose the variant-selection value for ``variant``.

    Exact code, then script/regional family, then ``zh``, then the keyless
    default, then the first supplied value. ``None`` means malformed.
    """
    codes: dict[str, str] = {}
    defaults: list[str] = []
    for segment in _split_unescaped(body, ";"):
        segment = segment.strip()
        if not segment:
            continue
        key, separator, value = segment.partition(":")
        if separator and _ZH_RULE_KEY_RE.match(key.strip()):
            normalized = normalize_variant(key.strip())
            if normalized is not None:
                codes.setdefault(normalized, value.strip())
        else:
            defaults.append(segment)
    if not codes and not defaults:
        return None
    for candidate in _variant_fallback_chain(variant):
        if candidate in codes:
            return codes[candidate]
    if "zh" in codes:
        return codes["zh"]
    if defaults:
        return ";".join(defaults)
    return next(iter(codes.values()), None)


def _variant_fallback_chain(variant: str) -> tuple[str, ...]:
    """Return variant codes from most to least specific for rule/selection lookup."""
    canonical = normalize_variant(variant)
    if canonical is None:
        return ()
    chain = [canonical]
    if canonical == "zh":
        chain.append("zh-hans")
    elif canonical.startswith("zh-hant-"):
        region = canonical.rsplit("-", 1)[-1]
        if region in _HANT_REGIONS:
            chain.append(f"zh-{region}")
        chain.append("zh-hant")
    elif canonical in {"zh-cn", "zh-sg", "zh-my"}:
        chain.append("zh-hans")
    elif canonical in {"zh-tw", "zh-hk", "zh-mo"}:
        chain.append("zh-hant")
    chain.append(_SCRIPT_BY_VARIANT[canonical])
    chain.append("zh")
    return tuple(dict.fromkeys(chain))


def _apply_rules(text: str, variant: str, rules: Sequence[_RuleGroup]) -> str:
    """Apply page-scoped conversion rules to a plain-text segment.

    Rules are applied as an ordered, first-definition-wins substitution and then
    repeated to a fixed point (bounded, with cycle detection) so a second
    ``convert_markup`` pass is a no-op. Source terms are matched literally; there
    is no regular-expression input from page text.
    """
    replacements = _replacement_map(rules, variant)
    if not replacements:
        return text
    sources = sorted((source for source in replacements if source), key=len, reverse=True)
    if not sources:
        return text
    pattern = re.compile("|".join(re.escape(source) for source in sources))
    current = text
    seen: set[str] = set()
    for _ in range(_MAX_RULE_PASSES):
        if current in seen:
            break
        seen.add(current)
        replaced = pattern.sub(lambda match: replacements[match.group(0)], current)
        if replaced == current:
            break
        current = replaced
    return current


def _replacement_map(rules: Sequence[_RuleGroup], variant: str) -> dict[str, str]:
    """Build ``source term -> target term`` replacements for ``variant``."""
    replacements: dict[str, str] = {}
    for group in rules:
        target = _rule_target(group, variant)
        if not target:
            continue
        for term in group.codes.values():
            if term and term != target:
                replacements.setdefault(term, target)
        if group.default and group.default != target:
            replacements.setdefault(group.default, target)
    return replacements


def _rule_target(group: _RuleGroup, variant: str) -> str | None:
    """Return the term a rule group maps to for ``variant``."""
    for candidate in _variant_fallback_chain(variant):
        if candidate in group.codes:
            return group.codes[candidate]
    if group.default:
        return group.default
    if group.codes:
        return next(iter(group.codes.values()))
    return None


# ---------------------------------------------------------------------------
# Source construct scanner


def _scan_construct(text: str, index: int) -> _Construct | None:
    """Return the next protected/convertible construct starting at ``index``."""
    if index >= len(text):
        return None

    char = text[index]

    if char == "<":
        construct = _scan_html(text, index)
        if construct is not None:
            return construct

    if char == "`":
        construct = _scan_code_span(text, index)
        if construct is not None:
            return construct

    if char == "~":
        construct = _scan_fenced_code(text, index)
        if construct is not None:
            return construct

    if text.startswith("[[", index):
        close = text.find("]]", index + 2)
        if close >= 0:
            return _Construct("wikilink", close + 2, text[index : close + 2])
        # Do not rescan the rest of the document for every unmatched opener.
        return _raw_to_end(text, index)

    if text.startswith("[", index) and _RE_EXTERNAL_OPEN.match(text, index):
        close = text.find("]", index + 2)
        if close >= 0:
            return _Construct("external", close + 1, text[index : close + 1])
        return _raw_to_end(text, index)

    if text.startswith("![", index):
        construct = _scan_markdown_image(text, index)
        if construct is not None:
            return construct

    if char == "[":
        construct = _scan_markdown_link(text, index)
        if construct is not None:
            return construct

    if text.startswith("{{", index):
        end = _scan_template(text, index)
        if end is not None:
            return _Construct("template", end, text[index:end])
        return _raw_to_end(text, index)

    if char in {"h", "H"}:
        match = _RE_BARE_URL.match(text, index)
        if match is not None:
            return _Construct("url", match.end(), match.group(0))

    if char in {"c", "C", "i", "I", "s", "S"}:
        construct = _scan_attribute(text, index)
        if construct is not None:
            return construct

    return None


def _scan_html(text: str, index: int) -> _Construct | None:
    """Protect a comment/declaration/tag, including raw-text element bodies."""
    if text.startswith("<!--", index):
        close = text.find("-->", index + 4)
        end = len(text) if close < 0 else close + 3
        return _Construct("html", end, text[index:end])
    if text.startswith("<!", index) or text.startswith("<?", index):
        close = text.find(">", index + 2)
        if close < 0:
            return None
        return _Construct("html", close + 1, text[index : close + 1])
    if not (text.startswith("</", index) or (index + 1 < len(text) and text[index + 1].isalpha())):
        return None
    tag_end = _find_tag_end(text, index)
    if tag_end is None:
        return _raw_to_end(text, index)
    raw = text[index:tag_end]
    match = _RE_TAG_NAME.match(raw)
    tag = match.group(1).lower() if match else ""
    if text.startswith("</", index) or not tag or tag not in _RAW_HTML_TAGS:
        return _Construct("html", tag_end, raw)
    if raw.rstrip().endswith("/>"):
        return _Construct("html", tag_end, raw)
    closing = re.search(rf"</\s*{re.escape(tag)}\s*>", text[tag_end:], re.IGNORECASE)
    if closing is None:
        return _Construct("html", len(text), text[index:])
    final_end = tag_end + closing.end()
    return _Construct("html", final_end, text[index:final_end])


def _scan_code_span(text: str, index: int) -> _Construct | None:
    """Protect a CommonMark inline code span and fenced code block."""
    fence = _scan_fenced_code(text, index)
    if fence is not None:
        return fence
    length = 0
    while index + length < len(text) and text[index + length] == "`":
        length += 1
    marker = "`" * length
    close = text.find(marker, index + length)
    if close < 0:
        return _raw_to_end(text, index)
    return _Construct("code", close + length, text[index : close + length])


def _scan_fenced_code(text: str, index: int) -> _Construct | None:
    """Protect a fenced code block that starts at ``index``."""
    line_start = text.rfind("\n", 0, index) + 1
    prefix = text[line_start:index]
    if prefix.strip():
        return None
    match = _RE_FENCE_OPEN.match(text[index:])
    if match is None:
        return None
    marker = match.group(1)
    fence_char = marker[0]
    fence_length = len(marker)
    cursor = index + len(match.group(0))
    newline = text.find("\n", cursor)
    if newline < 0:
        return _Construct("code", len(text), text[index:])
    cursor = newline + 1
    while cursor <= len(text):
        line_end = text.find("\n", cursor)
        if line_end < 0:
            line_end = len(text)
        line = text[cursor:line_end].strip()
        if line.startswith(fence_char * fence_length) and not line.strip(fence_char):
            return _Construct("code", line_end, text[index:line_end])
        if line_end >= len(text):
            break
        cursor = line_end + 1
    return _Construct("code", len(text), text[index:])


def _scan_markdown_image(text: str, index: int) -> _Construct | None:
    """Protect ``![alt](target)``/``![alt][ref]`` so alt text is not converted."""
    close = _find_bracket(text, index + 1, "]", "[")
    if close < 0:
        return None
    end = close + 1
    suffix = text[end : end + 1]
    if suffix == "(":
        paren = _find_bracket(text, end, ")", "(")
        if paren >= 0:
            end = paren + 1
    elif suffix == "[":
        bracket = _find_bracket(text, end, "]", "[")
        if bracket >= 0:
            end = bracket + 1
    return _Construct("mdimage", end, text[index:end])


def _scan_markdown_link(text: str, index: int) -> _Construct | None:
    """Protect a Markdown link destination while leaving its label convertible."""
    line_start = text.rfind("\n", 0, index) + 1
    if not text[line_start:index].strip() and _RE_REFERENCE_DEFINITION.match(text[index:]):
        line_end = text.find("\n", index)
        end = len(text) if line_end < 0 else line_end
        return _Construct("mdlink", end, text[index:end])
    close = _find_bracket(text, index, "]", "[")
    if close < 0:
        return None
    end = close + 1
    suffix = text[end : end + 1]
    if suffix == "(":
        paren = _find_bracket(text, end, ")", "(")
        if paren < 0:
            return None
        end = paren + 1
    elif suffix == "[":
        bracket = _find_bracket(text, end, "]", "[")
        if bracket < 0:
            return None
        end = bracket + 1
    else:
        return None
    return _Construct("mdlink", end, text[index:end])


def _find_bracket(text: str, start: int, closing: str, opening: str) -> int:
    """Return the matching bracket offset, honoring quotes and nesting.

    ``start`` may point at the opening bracket (the usual call) or at the first
    character inside it. An opening bracket at ``start`` is skipped rather than
    counted, so the first matching close belongs to that pair.
    """
    depth = 0
    quote: str | None = None
    index = start + 1 if start < len(text) and text[start] == opening else start
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == opening:
            depth += 1
        elif char == closing:
            if depth == 0:
                return index
            depth -= 1
        index += 1
    return -1


def _scan_template(text: str, index: int) -> int | None:
    """Return the end of a balanced ``{{...}}``/``{{{...}}}`` invocation."""
    depth = 0
    cursor = index
    while cursor < len(text):
        if text.startswith("{{{", cursor):
            depth += 1
            cursor += 3
        elif text.startswith("{{", cursor):
            depth += 1
            cursor += 2
        elif text.startswith("}}}", cursor) and depth:
            depth -= 1
            cursor += 3
        elif text.startswith("}}", cursor) and depth:
            depth -= 1
            cursor += 2
        else:
            cursor += 1
        if depth == 0 and cursor > index:
            return cursor
    return None


def _raw_to_end(text: str, index: int) -> _Construct:
    """Return the remainder of the document as one protected construct.

    Malformed openers degrade to the original text and avoid rescanning the rest
    of a hostile document for every character.
    """
    return _Construct("raw", len(text), text[index:])


def _scan_attribute(text: str, index: int) -> _Construct | None:
    """Protect a ``class="..."``/``id="..."``/``style="..."`` fragment."""
    if index > 0 and (text[index - 1].isalnum() or text[index - 1] in {"_", "-"}):
        return None
    match = _RE_ATTRIBUTE_HEAD.match(text[index:])
    if match is None:
        return None
    cursor = index + len(match.group(0))
    if cursor >= len(text):
        return None
    quote = text[cursor]
    if quote in {'"', "'"}:
        close = text.find(quote, cursor + 1)
        if close < 0:
            return None
        return _Construct("attribute", close + 1, text[index : close + 1])
    close = cursor
    while close < len(text) and not text[close].isspace() and text[close] not in "|}]":
        close += 1
    return _Construct("attribute", close, text[index:close])


def _convert_wikilink(
    raw: str,
    variant: str,
    rules: Sequence[_RuleGroup],
    depth: int,
) -> str:
    """Convert a wiki-link caption without changing its target."""
    inner = raw[2:-2]
    target, separator, rest = inner.partition("|")
    if separator:
        converted = "|".join(
            _convert_segment(part, variant, rules, depth + 1) for part in rest.split("|")
        )
        return f"[[{target}|{converted}]]"
    if _is_non_text_link(target):
        return raw
    # The renderer drops a #fragment from the displayed label, so convert only
    # the page part while keeping the full target (including the fragment).
    label_target = target.split("#", 1)[0]
    label = _convert_segment(label_target, variant, rules, depth + 1)
    if label == label_target:
        return raw
    # The displayed label is converted but the stored target is untouched.
    return f"[[{target}|{label}]]"


def _is_non_text_link(target: str) -> bool:
    """Return whether an unlabelled link has no visible prose label."""
    prefix, separator, _rest = target.strip().partition(":")
    if not separator:
        return False
    return prefix.strip().replace("_", " ").casefold() in _NON_TEXT_NAMESPACES


def _convert_external(
    raw: str,
    variant: str,
    rules: Sequence[_RuleGroup],
    depth: int,
) -> str:
    """Convert an external-link label without changing its URL."""
    match = re.match(r"^\[(\S+)(.*)\]$", raw, re.DOTALL)
    if match is None:
        return raw
    url, label = match.group(1), match.group(2)
    if not label.strip():
        return raw
    return f"[{url}{_convert_segment(label, variant, rules, depth + 1)}]"


def _convert_markdown_link(
    raw: str,
    variant: str,
    rules: Sequence[_RuleGroup],
    depth: int,
) -> str:
    """Convert a Markdown link label while copying its destination."""
    if _RE_REFERENCE_DEFINITION.match(raw):
        return raw
    close = _find_bracket(raw, 0, "]", "[")
    if close < 0:
        return raw
    label = raw[1:close]
    return f"[{_convert_segment(label, variant, rules, depth + 1)}]{raw[close + 1:]}"


def _split_unescaped(value: str, separator: str) -> list[str]:
    """Split ``value`` on ``separator`` while dropping backslash escapes."""
    parts: list[str] = []
    current: list[str] = []
    escaped = False
    for char in value:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == separator:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    parts.append("".join(current))
    return parts


__all__ = [
    "ZH_VARIANTS",
    "convert_html",
    "convert_markup",
    "convert_text",
    "language_options",
    "normalize_variant",
    "script_language_for",
    "variant_for_request",
    "variant_label",
    "zhconv_code_for",
]
