"""Declarative registry for the special-page listings."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.translation import gettext

Cell = dict[str, str]
ListingSource = Callable[[HttpRequest, dict[str, str]], "QuerySet[Any] | Sequence[Any]"]

SECTION_ORDER = ("maintenance", "pages", "files", "links", "users", "system")
"""Display order for listing sections."""

SECTION_LABELS = {
    "maintenance": "Maintenance",
    "pages": "Pages",
    "files": "Files",
    "links": "Links",
    "users": "Users",
    "system": "System",
}
"""English labels for the section keys; translated at render time."""


def section_label(section: str) -> str:
    """Return the translated display label for a section key."""
    return gettext(SECTION_LABELS.get(section, section.replace("_", " ").title()))


def translate_listing(listing: Listing) -> Listing:
    """Return a copy of ``listing`` with its display strings translated."""
    return replace(
        listing,
        title=gettext(listing.title),
        description=gettext(listing.description),
        empty_message=gettext(listing.empty_message),
        columns=tuple(replace(column, label=gettext(column.label)) for column in listing.columns),
        params=tuple(replace(param, label=gettext(param.label)) for param in listing.params),
    )


@dataclass(frozen=True)
class Column:
    """One column in a listing table."""

    key: str
    label: str
    kind: str = "text"


@dataclass(frozen=True)
class Param:
    """One validated query-string parameter.

    ``choices`` holds ``(value, label)`` pairs rendered as a select control;
    when empty the UI derives choices from the parameter name (see
    :func:`param_choices`) or falls back to a text input.
    """

    name: str
    label: str
    max_length: int = 255
    choices: tuple[tuple[str, str], ...] = ()


def param_choices(param: Param) -> list[tuple[str, str]]:
    """Return select choices for a listing parameter, derived by name.

    Namespace, group, protection and log filters get real dropdowns instead
    of free-text boxes; free-form parameters (titles, prefixes, users)
    return an empty list and keep their text input.
    """
    if param.choices:
        return list(param.choices)
    name = param.name
    if name == "namespace":
        from apps.core.namespaces import namespaces_info

        return [(str(info["id"]), str(info["name"] or "(Main)")) for info in namespaces_info()]
    if name == "group":
        from django.contrib.auth.models import Group

        return [
            (group, group)
            for group in Group.objects.order_by("name").values_list("name", flat=True)
        ]
    if name == "action":
        from apps.core.models.protection import ProtectionAction

        return [(value, value) for value in ProtectionAction.values]
    if name == "level":
        from apps.core.models.protection import ProtectionLevel

        return [(value, value) for value in ProtectionLevel.values]
    if name == "expiry":
        return [
            ("indefinite", "Indefinite"),
            ("expired", "Expired"),
            ("active", "Active"),
            ("soon", "Expiring soon"),
        ]
    if name == "autoblock":
        return [("1", "Autoblocks only"), ("0", "Direct blocks only")]
    if name == "target_type":
        return [("user", "User"), ("ip", "IP address"), ("range", "IP range")]
    if name == "days":
        return [
            ("1", "Last day"),
            ("7", "Last 7 days"),
            ("30", "Last 30 days"),
            ("90", "Last 90 days"),
        ]
    if name == "prop":
        return [("displaytitle", "Display title"), ("defaultsort", "Default sort key")]
    if name == "mime":
        return [
            ("image/png", "image/png"),
            ("image/jpeg", "image/jpeg"),
            ("image/gif", "image/gif"),
            ("image/webp", "image/webp"),
            ("image/svg+xml", "image/svg+xml"),
            ("application/pdf", "application/pdf"),
        ]
    return []


@dataclass(frozen=True)
class Listing:
    """A paginated, permission-checked table rendered by one generic view."""

    slug: str
    title: str
    description: str
    section: str
    columns: tuple[Column, ...]
    source: ListingSource
    row: Callable[[Any, Any], list[Cell]]
    """Render one source object for the requesting user, e.g. ``row(obj, user)``."""
    params: tuple[Param, ...] = ()
    empty_message: str = "Nothing to show."
    required_action: str | None = None
    """Extra permission action required to view the listing (e.g. ``"block"``)."""
    decorate: Callable[[HttpRequest, Sequence[Any]], None] | None = None
    """Optional bulk-decoration hook run once with the rendered page's objects.

    A listing may need values from a related row that is not reachable through the
    logged model (for example the namespace of a page referenced by an operation
    log). A decorate hook resolves those values in one query and stores them on the
    objects so ``row`` stays free of per-row queries.
    """


LISTINGS: dict[str, Listing] = {}
"""All tabular special-page listings, keyed by route slug."""


def get_listing(slug: str, registry: Mapping[str, Listing] | None = None) -> Listing | None:
    """Return the listing registered under ``slug``, if any."""
    return (LISTINGS if registry is None else registry).get(slug)


def listing_sections(
    registry: Mapping[str, Listing] | None = None,
) -> list[tuple[str, tuple[Listing, ...]]]:
    """Group listings into ordered sections for the index page."""
    entries = (LISTINGS if registry is None else registry).values()
    grouped: dict[str, list[Listing]] = {}
    for listing in entries:
        grouped.setdefault(listing.section, []).append(listing)

    order = {section: index for index, section in enumerate(SECTION_ORDER)}
    sections = sorted(
        grouped,
        key=lambda section: (order.get(section, len(order)), section),
    )
    return [
        (section, tuple(sorted(grouped[section], key=lambda item: item.slug)))
        for section in sections
    ]


def resolve_params(listing: Listing, query_params: Mapping[str, str]) -> dict[str, str]:
    """Return validated, trimmed and length-limited values for a listing's params."""
    resolved: dict[str, str] = {}
    for param in listing.params:
        value = query_params.get(param.name, "")
        resolved[param.name] = str(value).strip()[: param.max_length]
    return resolved
