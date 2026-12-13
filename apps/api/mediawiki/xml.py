"""MediaWiki ``format=xml`` rendering for the Action API adapter.

MediaWiki clients that send ``format=xml`` expect the same logical response
object as ``format=json`` rendered as XML. Djanki keeps one Python response
shape and serializes it here, so every module and the error envelope gain XML
support without a second implementation.

The converter is deliberately generic: dictionaries become nested elements,
lists become repeated ``<item>`` elements, scalars become text, ``True`` becomes
an empty element and ``False``/``None`` become an empty or ``false`` element.
Two shapes get a MediaWiki-specific treatment: ``query.pages`` renders one
``<page pageid="...">`` per page, and the top-level ``error`` object renders its
``code``/``info`` as attributes.
"""

from __future__ import annotations

import re
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.renderers import BaseRenderer

_INVALID_NAME = re.compile(r"[^A-Za-z0-9_.-]")

#: Characters XML 1.0 cannot represent, replaced with U+FFFD.
_INVALID_XML_CHARS = re.compile(r"[^\u0009\u000a\u000d -퟿-�\U00010000-\U0010ffff]")

#: Fields MediaWiki renders as attributes on a ``<page>`` element.
_PAGE_ATTRIBUTES = ("pageid", "ns", "title", "missing")


def _safe_text(value: object) -> str:
    """Return ``value`` as XML-safe character data."""
    text = str(value)
    return escape(_INVALID_XML_CHARS.sub("�", text))


def _xml_name(raw: object) -> str:
    """Convert an arbitrary mapping key into a legal XML element name."""
    name = _INVALID_NAME.sub("_", str(raw))
    if not name or name[0].isdigit() or name.startswith("-"):
        name = f"_{name.lstrip('-')}"
    return name


def _scalar(tag: str, value: object) -> str:
    """Render one scalar value as a complete element."""
    if value is None:
        return f"<{tag} />"
    if isinstance(value, bool):
        return f"<{tag} />" if value else f"<{tag}>false</{tag}>"
    return f"<{tag}>{_safe_text(value)}</{tag}>"


def _attributes(values: dict[Any, Any]) -> str:
    """Render an attribute string in insertion order from a mapping."""
    parts: list[str] = []
    for key in values:
        raw = _INVALID_XML_CHARS.sub("�", str(values[key]))
        parts.append(f" {_xml_name(key)}={quoteattr(raw)}")
    return "".join(parts)


def _page(key: object, payload: object) -> str:
    """Render one ``query.pages`` entry as a MediaWiki-style ``<page>``."""
    if not isinstance(payload, dict):
        return _scalar("page", payload)
    attributes: dict[str, Any] = {}
    children: list[str] = []
    for name in _PAGE_ATTRIBUTES:
        if name in payload:
            attributes[name] = payload[name]
    if "pageid" not in attributes:
        attributes["pageid"] = key
    for name, value in payload.items():
        if name in _PAGE_ATTRIBUTES:
            continue
        children.append(_element(_xml_name(name), value))
    body = "".join(children)
    return (
        f"<page{_attributes(attributes)}>{body}</page>"
        if body
        else (f"<page{_attributes(attributes)} />")
    )


def _dict(tag: str, value: dict[str, Any]) -> str:
    """Render a mapping as one element with its keys as child elements."""
    if set(value) == {"*"} and not isinstance(value["*"], (dict, list)):
        return f"<{tag}>{_safe_text(value['*'])}</{tag}>"
    if tag == "pages":
        body = "".join(_page(key, item) for key, item in value.items())
        return f"<pages>{body}</pages>" if body else "<pages />"
    body = "".join(_element(_xml_name(key), item) for key, item in value.items())
    return f"<{tag}>{body}</{tag}>" if body else f"<{tag} />"


def _element(tag: str, value: object) -> str:
    """Render any logical value as an XML element named ``tag``."""
    if isinstance(value, dict):
        return _dict(tag, value)
    if isinstance(value, (list, tuple)):
        body = "".join(_element("item", item) for item in value)
        return f"<{tag}>{body}</{tag}>" if body else f"<{tag} />"
    return _scalar(tag, value)


def _error(payload: dict[str, Any]) -> str:
    """Render the top-level MediaWiki error object."""
    attributes = {key: payload[key] for key in ("code", "info") if key in payload}
    children = "".join(
        _element(_xml_name(key), value)
        for key, value in payload.items()
        if key not in {"code", "info"}
    )
    if children:
        return f"<error{_attributes(attributes)}>{children}</error>"
    return f"<error{_attributes(attributes)} />"


class MediaWikiXMLRenderer(BaseRenderer):
    """DRF renderer that emits the Action API object as MediaWiki XML."""

    media_type = "text/xml"
    format = "xml"
    charset = "utf-8"

    def render(self, data: object, accepted_media_type=None, renderer_context=None) -> str:
        """Render ``data`` as a complete XML document."""
        return serialize_response(data if data is not None else {})


class MediaWikiContentNegotiation(DefaultContentNegotiation):
    """Content negotiation that defers unknown ``format`` values to validation.

    DRF treats an unknown ``?format=`` override as an HTTP 404 before the view
    runs. The Action API adapter instead reports a MediaWiki ``badvalue`` error,
    so an unknown suffix falls back to the default renderer and the serializer
    rejects the parameter.
    """

    def select_renderer(self, request, renderers, format_suffix=None):
        """Fall back to the first renderer when the requested format is unknown."""
        requested = format_suffix or request.query_params.get(self.settings.URL_FORMAT_OVERRIDE)
        available = {renderer.format for renderer in renderers}
        if requested and requested not in available:
            # Do not call the parent: it would read the override again and raise
            # Http404. The first renderer (JSON) lets the serializer report the
            # bad ``format`` value instead.
            renderer = renderers[0]
            return renderer, renderer.media_type
        return super().select_renderer(request, renderers, format_suffix)


def serialize_response(payload: object) -> str:
    """Render an Action API response object as a complete XML document.

    The root element is ``<api>``; an ``error`` object at the top level is
    rendered with its ``code`` and ``info`` as attributes.
    """
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        error = payload["error"]
        rest = {key: value for key, value in payload.items() if key != "error"}
        body = _error(error) + "".join(
            _element(_xml_name(key), value) for key, value in rest.items()
        )
    elif isinstance(payload, dict):
        body = "".join(_element(_xml_name(key), value) for key, value in payload.items())
    elif isinstance(payload, (list, tuple)):
        body = "".join(_element("item", item) for item in payload)
    else:
        body = _scalar("value", payload)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' f"<api>{body}</api>\n"
