"""Canonical tracking category names and the built-in hidden set.

These categories are created by the server (template expansion), never by editors.
They are real categories with an active ``CategoryBinding`` so their pages can list
affected pages, but they are hidden from ordinary category footers and MediaWiki
``prop=categories`` output regardless of whether a category page exists.
"""

from __future__ import annotations

from collections.abc import Iterable

from apps.core.namespaces import CATEGORY
from apps.core.titles import normalize_title

TRACKING_SCRIPT_ERRORS = "Pages with script errors"
"""Membership added when Lua, ``#invoke`` or a budget abort fails an expansion."""

TRACKING_TEMPLATE_LOOPS = "Pages with template loops"
"""Membership added when template cycles or the nesting limit truncate expansion."""

TRACKING_CATEGORY_TITLES = frozenset({TRACKING_SCRIPT_ERRORS, TRACKING_TEMPLATE_LOOPS})
"""Server-managed tracking category display titles."""

SYSTEM_HIDDEN_CATEGORY_KEYS = frozenset(
    normalize_title(title, CATEGORY).key for title in TRACKING_CATEGORY_TITLES
)
"""Normalized keys hidden from ordinary readers independent of page existence."""


def is_system_hidden_category(key: str) -> bool:
    """Return whether ``key`` is a built-in server-managed tracking category."""
    return key in SYSTEM_HIDDEN_CATEGORY_KEYS


def system_hidden_category_keys(keys: Iterable[str]) -> set[str]:
    """Return the subset of normalized ``keys`` in the built-in hidden set."""
    return {key for key in keys if key in SYSTEM_HIDDEN_CATEGORY_KEYS}
