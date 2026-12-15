"""MediaWiki TemplateData parsing, validation and atomic updates.

TemplateData lives in a ``<templatedata>{ ... }</templatedata>`` block inside a
Template-namespace page's main-slot text. This module treats that block as inert
JSON: it never runs the template engine, Lua or parser functions over the block,
and it only reads or rewrites the exact JSON span while preserving every byte of
surrounding wikitext.

Supported schema subset (ADR 0052):

* top level: ``description``, ``params``, ``paramOrder``, ``format``, ``maps``
* each parameter: ``label``, ``description``, ``type``, ``required``, ``default``,
  ``example``, ``aliases``, ``suggestedvalues``

Unknown keys are preserved verbatim so a round trip through the editor does not
silently drop data a newer MediaWiki extension might understand.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Final

from django.db import transaction

from apps.core.constants import SlotRole
from apps.core.exceptions import (
    ContentValidationError,
    DomainError,
    PageNotFound,
    RevisionStateError,
)
from apps.core.models.page import Page
from apps.core.namespaces import TEMPLATE
from apps.core.permissions import require
from apps.core.services.revisions import edit_conflict, get_revision_state

#: Parameter types documented by MediaWiki's TemplateData extension.
PARAM_TYPES: Final[tuple[str, ...]] = (
    "unknown",
    "string",
    "line",
    "number",
    "boolean",
    "date",
    "url",
    "wiki-page-name",
    "wiki-file-name",
    "wiki-user-name",
    "wiki-template-name",
    "content",
    "unbalanced-wikitext",
    "reference",
    "external-id",
)
PARAM_TYPE_SET: Final[frozenset[str]] = frozenset(PARAM_TYPES)

#: Allowed top-level ``format`` values.
FORMATS: Final[frozenset[str]] = frozenset({"inline", "block"})

_OPEN_RE = re.compile(r"<templatedata\b[^>]*>", re.IGNORECASE)
_CLOSE_RE = re.compile(r"</templatedata\s*>", re.IGNORECASE)
_BLOCK_RE = re.compile(
    r"<templatedata\b[^>]*>.*?</templatedata\s*>",
    re.IGNORECASE | re.DOTALL,
)

_PARAM_STRING_KEYS: Final[tuple[str, ...]] = ("label", "description", "example")


class InvalidTemplateData(ContentValidationError):
    """The ``<templatedata>`` block is malformed or outside the supported schema."""

    code = "invalid_templatedata"
    default_message = "Invalid TemplateData"


class TemplateDataNotFound(DomainError):
    """The template page has no ``<templatedata>`` block."""

    code = "templatedata_not_found"
    http_status = 404
    default_message = "This template has no TemplateData"


@dataclass(frozen=True)
class TemplateDataBlock:
    """A located ``<templatedata>`` block and its validated JSON payload."""

    start: int
    end: int
    data: dict[str, Any]


@dataclass(frozen=True)
class _Span:
    """The character span of a ``<templatedata>`` element."""

    start: int
    end: int
    closed: bool


def _locate_span(text: str) -> _Span | None:
    """Return the span of the first ``<templatedata>`` element, if any.

    An opening tag without a closing tag spans to the end of the text so a
    malformed block can still be replaced by the editor.
    """
    opening = _OPEN_RE.search(text)
    if opening is None:
        return None
    closing = _CLOSE_RE.search(text, opening.end())
    if closing is None:
        return _Span(start=opening.start(), end=len(text), closed=False)
    return _Span(start=opening.start(), end=closing.end(), closed=True)


def _require_string(value: object, path: str) -> str:
    """Return ``value`` when it is a string, else raise a field-specific error."""
    if not isinstance(value, str):
        raise InvalidTemplateData(f"{path} must be a string")
    return value


def _validate_aliases(value: object, path: str) -> None:
    """Validate an ``aliases`` list of non-empty strings."""
    if not isinstance(value, list):
        raise InvalidTemplateData(f"{path} must be a list of parameter names")
    for index, alias in enumerate(value):
        if not isinstance(alias, str) or not alias.strip():
            raise InvalidTemplateData(f"{path}[{index}] must be a non-empty string")


def _validate_suggested_values(value: object, path: str) -> None:
    """Validate ``suggestedvalues`` as strings or ``{value, label?}`` objects."""
    if not isinstance(value, list):
        raise InvalidTemplateData(f"{path} must be a list")
    for index, item in enumerate(value):
        item_path = f"{path}[{index}]"
        if isinstance(item, str):
            continue
        if not isinstance(item, dict):
            raise InvalidTemplateData(f"{item_path} must be a string or an object")
        if not isinstance(item.get("value"), str):
            raise InvalidTemplateData(f"{item_path}.value must be a string")
        if "label" in item:
            _require_string(item["label"], f"{item_path}.label")


def _validate_param(name: str, value: object) -> None:
    """Validate one entry of the top-level ``params`` object."""
    path = f"params[{name!r}]"
    if not isinstance(value, dict):
        raise InvalidTemplateData(f"{path} must be an object")
    for key in _PARAM_STRING_KEYS:
        if key in value:
            _require_string(value[key], f"{path}.{key}")
    if "type" in value:
        param_type = value["type"]
        if not isinstance(param_type, str) or param_type not in PARAM_TYPE_SET:
            raise InvalidTemplateData(f"{path}.type must be one of: {', '.join(PARAM_TYPES)}")
    if "required" in value and not isinstance(value["required"], bool):
        raise InvalidTemplateData(f"{path}.required must be true or false")
    if "default" in value and not isinstance(value["default"], (str, int, float, bool)):
        raise InvalidTemplateData(f"{path}.default must be a string, number or boolean")
    if "aliases" in value:
        _validate_aliases(value["aliases"], f"{path}.aliases")
    if "suggestedvalues" in value:
        _validate_suggested_values(value["suggestedvalues"], f"{path}.suggestedvalues")


def _validate_maps(value: object) -> None:
    """Validate the optional top-level ``maps`` object."""
    if not isinstance(value, dict):
        raise InvalidTemplateData("maps must be an object")
    for map_name, mapping in value.items():
        if not isinstance(map_name, str) or not map_name:
            raise InvalidTemplateData("maps keys must be non-empty strings")
        path = f"maps[{map_name!r}]"
        if not isinstance(mapping, dict):
            raise InvalidTemplateData(f"{path} must be an object")
        if "name" in mapping:
            _require_string(mapping["name"], f"{path}.name")
        if "params" in mapping:
            params = mapping["params"]
            if not isinstance(params, dict):
                raise InvalidTemplateData(f"{path}.params must be an object")
            for param_name, column in params.items():
                column_path = f"{path}.params[{param_name!r}]"
                if not isinstance(param_name, str) or not param_name:
                    raise InvalidTemplateData(f"{path}.params keys must be strings")
                if isinstance(column, str):
                    continue
                if not isinstance(column, list):
                    raise InvalidTemplateData(
                        f"{column_path} must be a string or a list of strings"
                    )
                for index, item in enumerate(column):
                    if not isinstance(item, str) or not item.strip():
                        raise InvalidTemplateData(
                            f"{column_path}[{index}] must be a non-empty string"
                        )


def validate_templatedata(data: object) -> dict[str, Any]:
    """Validate a parsed TemplateData object and return it unchanged.

    Unknown keys are tolerated so document data written for a newer MediaWiki
    release survives an edit round trip. Only the documented subset is type
    checked.

    Raises:
        InvalidTemplateData: If the payload is not an object or a known field has
            the wrong shape.
    """
    if not isinstance(data, dict):
        raise InvalidTemplateData("TemplateData must be a JSON object")
    if "description" in data:
        _require_string(data["description"], "description")
    if "params" in data:
        params = data["params"]
        if not isinstance(params, dict):
            raise InvalidTemplateData("params must be an object")
        for name, param in params.items():
            if not isinstance(name, str) or not name.strip():
                raise InvalidTemplateData("params keys must be non-empty strings")
            _validate_param(name, param)
    if "paramOrder" in data:
        order = data["paramOrder"]
        if not isinstance(order, list):
            raise InvalidTemplateData("paramOrder must be a list of parameter names")
        for index, name in enumerate(order):
            if not isinstance(name, str) or not name.strip():
                raise InvalidTemplateData(f"paramOrder[{index}] must be a non-empty string")
    if "format" in data:
        fmt = data["format"]
        if not isinstance(fmt, str) or fmt not in FORMATS:
            raise InvalidTemplateData("format must be one of: " + ", ".join(sorted(FORMATS)))
    if "maps" in data:
        _validate_maps(data["maps"])
    return data


def find_templatedata_block(text: str) -> TemplateDataBlock | None:
    """Locate and parse the first ``<templatedata>`` block in ``text``.

    Returns ``None`` when the text has no such block. Wikitext before and after
    the block is irrelevant to parsing.

    Raises:
        InvalidTemplateData: If the block is unterminated, is not JSON, or fails
            schema validation.
    """
    span = _locate_span(text)
    if span is None:
        return None
    if not span.closed:
        raise InvalidTemplateData("The <templatedata> block is not closed")
    raw = text[span.start : span.end]
    opening = _OPEN_RE.match(raw)
    closing = _CLOSE_RE.search(raw, opening.end() if opening else 0)
    if opening is None or closing is None:
        raise InvalidTemplateData("The <templatedata> block is malformed")
    body = raw[opening.end() : closing.start()]
    try:
        parsed: object = json.loads(body)
    except json.JSONDecodeError as exc:
        raise InvalidTemplateData(
            "The <templatedata> block is not valid JSON: "
            f"{exc.msg} at line {exc.lineno} column {exc.colno}"
        ) from exc
    if not isinstance(parsed, dict):
        raise InvalidTemplateData("TemplateData must be a JSON object")
    validate_templatedata(parsed)
    return TemplateDataBlock(start=span.start, end=span.end, data=parsed)


def parse_templatedata(text: str) -> dict[str, Any] | None:
    """Return the validated TemplateData object in ``text``, or ``None``."""
    block = find_templatedata_block(text)
    return block.data if block is not None else None


def format_templatedata_block(data: dict[str, Any]) -> str:
    """Render a validated TemplateData object as a stable, formatted block."""
    validate_templatedata(data)
    body = json.dumps(data, ensure_ascii=False, indent=2)
    return f"<templatedata>\n{body}\n</templatedata>"


def replace_templatedata(text: str, data: dict[str, Any]) -> str:
    """Return ``text`` with its ``<templatedata>`` block replaced or appended.

    Every character outside the first block is preserved exactly. When no block
    exists the formatted block is appended after a blank line (or directly when
    the page is empty). An unterminated opening tag is replaced through the end
    of the text so the editor can repair a broken block.
    """
    rendered = format_templatedata_block(data)
    span = _locate_span(text)
    if span is None:
        if not text:
            return rendered
        separator = "\n" if text.endswith("\n") else "\n\n"
        return f"{text}{separator}{rendered}"
    suffix = text[span.end :] if span.closed else ""
    return f"{text[: span.start]}{rendered}{suffix}"


def strip_templatedata(text: str) -> str:
    """Remove every ``<templatedata>`` block from text before rendering or expansion.

    TemplateData is inert document metadata, so it must never be rendered as page
    content or expanded as wikitext. An unterminated block removes the rest of the
    text, which prevents template syntax inside the JSON from executing.
    """
    stripped = _BLOCK_RE.sub("", text)
    opening = _OPEN_RE.search(stripped)
    if opening is not None:
        return stripped[: opening.start()]
    return stripped


def summarize_templatedata(data: dict[str, Any]) -> dict[str, Any]:
    """Return the description, format, maps and parameter rows for the browser.

    ``default`` keeps its JSON type (string, number or boolean) alongside a
    ``default_display`` string and ``has_default`` flag, so a default of ``0``
    or ``false`` is neither hidden nor flattened to text. ``suggestedvalues``
    rows carry the raw list plus a display string per entry.
    """
    raw_description = data.get("description")
    description = raw_description if isinstance(raw_description, str) else ""
    raw_params = data.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    raw_order = data.get("paramOrder")
    order = raw_order if isinstance(raw_order, list) else []
    names: list[str] = []
    for name in order:
        if isinstance(name, str) and name in params and name not in names:
            names.append(name)
    for name in params:
        if isinstance(name, str) and name not in names:
            names.append(name)

    rows: list[dict[str, Any]] = []
    for name in names:
        param = params.get(name)
        if not isinstance(param, dict):
            continue
        raw_aliases = param.get("aliases")
        aliases = (
            [alias for alias in raw_aliases if isinstance(alias, str)]
            if isinstance(raw_aliases, list)
            else []
        )
        label = param.get("label")
        description_value = param.get("description")
        param_type = param.get("type")
        default = param.get("default")
        raw_suggested = param.get("suggestedvalues")
        suggested = raw_suggested if isinstance(raw_suggested, list) else []
        rows.append(
            {
                "name": name,
                "label": label if isinstance(label, str) else "",
                "description": description_value if isinstance(description_value, str) else "",
                "type": param_type if isinstance(param_type, str) else "unknown",
                "required": param.get("required") is True,
                "has_default": "default" in param,
                "default": default,
                "default_display": (
                    json.dumps(default, ensure_ascii=False) if "default" in param else ""
                ),
                "example": (param["example"] if isinstance(param.get("example"), str) else ""),
                "aliases": aliases,
                "suggestedvalues": suggested,
                "suggestedvalues_display": [
                    (
                        item
                        if isinstance(item, str)
                        else (
                            str(item.get("label") or item.get("value") or "")
                            if isinstance(item, dict)
                            else ""
                        )
                    )
                    for item in suggested
                ],
            }
        )
    raw_format = data.get("format")
    raw_maps = data.get("maps")
    return {
        "description": description,
        "format": raw_format if isinstance(raw_format, str) else "",
        "maps": raw_maps if isinstance(raw_maps, dict) else {},
        "params": rows,
    }


def set_templatedata(
    *,
    page_id: int,
    author,
    base_revid: int,
    data: object,
    comment: str = "",
    minor: bool = False,
):
    """Create an ordinary revision that replaces a template page's TemplateData.

    The write goes through :func:`apps.core.services.pages.edit_page`, so the
    mandatory ``base_revid`` check, edit permission, protection, spam blacklist,
    operation log and revision invariants all apply. Only Template-namespace pages
    may store TemplateData.

    Raises:
        InvalidTemplateData: If the payload or the existing block is malformed, or
            the page is not in the Template namespace.
        PageNotFound: If ``page_id`` does not exist.
        EditConflict: If ``base_revid`` is stale.
    """
    if base_revid is None:
        raise ContentValidationError("base_revid is required")
    validated = validate_templatedata(data)
    # Imported lazily so this module stays importable from the transclusion path
    # without pulling in the whole page write stack at module load time.
    from apps.core.services.pages import edit_page

    with transaction.atomic():
        try:
            page = Page.objects.select_for_update().get(pk=page_id)
        except Page.DoesNotExist as exc:
            raise PageNotFound(details={"page_id": page_id}) from exc
        if page.namespace != TEMPLATE:
            raise InvalidTemplateData("TemplateData is only supported on Template pages")
        require(author, "edit", page)
        revision = page.current_revision
        if revision is None:
            raise RevisionStateError(details={"page_id": page.pk})
        if revision.pk != base_revid:
            raise edit_conflict(base_revid=base_revid, page=page)
        current_text = get_revision_state(revision)[SlotRole.MAIN].text
        updated_text = replace_templatedata(current_text, validated)
        result = edit_page(
            page_id=page.pk,
            author=author,
            base_revid=base_revid,
            main=updated_text,
            comment=comment or "Update TemplateData",
            minor=minor,
        )
        return result.value
