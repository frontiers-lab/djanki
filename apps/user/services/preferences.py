"""Read and validate per-user preferences."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qsl, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import IntegrityError

from apps.user.exceptions import InvalidPreferences
from apps.user.models import RecentChangesBookmark, UserPreferences

MAX_DAYS = 3650
MAX_ROWS = 500
"""Bounds shared by recent changes and the watchlist."""

SAVED_FILTER_KEYS = frozenset(
    {
        "days",
        "limit",
        "namespace",
        "user",
        "tag",
        "logtype",
        "since",
        "from",
        "to",
        "subpageof",
        "hideminor",
        "hidebots",
        "hideanons",
        "hideliu",
        "hidemyself",
        "hidepatrolled",
        "hidelog",
        "hidecategorization",
        "group",
    }
)
"""Query parameters a saved recent-changes filter may store."""

SAVED_FILTER_MAX_LENGTH = 2000
"""Maximum stored length of one saved filter query string."""

HIGHLIGHT_FIELDS = frozenset({"title", "namespace", "tag"})
"""Fields a saved highlight rule can match."""

DEFAULT_HIGHLIGHT_CLASS = "rc-highlight"
"""CSS class used when a rule names a pattern but no class."""

_CSS_CLASS_RE = re.compile(r"^[A-Za-z_-][A-Za-z0-9_-]{0,63}$")

BOOLEAN_FIELDS = frozenset(
    {
        "email_allow",
        "email_allow_new_users",
        "watch_on_edit",
        "watch_on_create",
        "watchlist_hide_minor",
        "watchlist_hide_bots",
        "watchlist_email",
        "rc_hide_minor",
        "rc_hide_bots",
        "rc_hide_anons",
        "rc_hide_patrolled",
        "rc_hide_myself",
    }
)

BOUNDED_FIELDS = {
    "watchlist_days": MAX_DAYS,
    "watchlist_limit": MAX_ROWS,
    "rc_days": MAX_DAYS,
    "rc_limit": MAX_ROWS,
}

TEXT_FIELDS = frozenset({"language", "timezone", "signature", "text_direction"})

TEXT_DIRECTIONS = frozenset({"ltr", "rtl"})
"""Explicit interface directions; an empty value follows the language."""

EDITABLE_FIELDS = BOOLEAN_FIELDS | frozenset(BOUNDED_FIELDS) | TEXT_FIELDS | {"gadgets"}


def get_preferences(user) -> UserPreferences:
    """Return ``user``'s preference row, creating it with defaults when absent."""
    preferences, _ = UserPreferences.objects.get_or_create(user=user)
    return preferences


def _language_codes() -> set[str]:
    """Return the language codes this site advertises."""
    return {code for code, _label in settings.LANGUAGES}


def _validate_language(value: str) -> str:
    """Return a normalized language code, rejecting unknown codes."""
    code = (value or "").strip().lower()
    if not code:
        return ""
    if code not in _language_codes():
        raise InvalidPreferences("That interface language is not available.")
    return code


def _validate_text_direction(value: str) -> str:
    """Return ``ltr``, ``rtl`` or an empty string for automatic, rejecting others."""
    direction = (value or "").strip().lower()
    if not direction:
        return ""
    if direction not in TEXT_DIRECTIONS:
        raise InvalidPreferences("That text direction is not available.")
    return direction


def _validate_timezone(value: str) -> str:
    """Return a validated IANA timezone name, or an empty string."""
    name = (value or "").strip()
    if not name:
        return ""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidPreferences("That timezone is not recognized.") from exc
    return name


def _validate_bounded(name: str, value: Any) -> int:
    """Return a bounded positive integer for a day/limit field."""
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise InvalidPreferences(f"{name} must be a number.") from exc
    if number < 1 or number > BOUNDED_FIELDS[name]:
        raise InvalidPreferences(f"{name} must be between 1 and {BOUNDED_FIELDS[name]}.")
    return number


def update_preferences(user, **fields: Any) -> UserPreferences:
    """Validate and persist the supplied preference fields.

    Unknown fields are ignored rather than rejected, so form/API layers can pass
    their cleaned data verbatim. Validation errors raise ``InvalidPreferences``.

    Returns:
        The refreshed preference row.
    """
    preferences = get_preferences(user)
    changed: list[str] = []

    for name, value in fields.items():
        if name not in EDITABLE_FIELDS:
            continue
        if name in BOOLEAN_FIELDS:
            setattr(preferences, name, bool(value))
        elif name in BOUNDED_FIELDS:
            setattr(preferences, name, _validate_bounded(name, value))
        elif name == "language":
            preferences.language = _validate_language(str(value))
        elif name == "timezone":
            preferences.timezone = _validate_timezone(str(value))
        elif name == "text_direction":
            preferences.text_direction = _validate_text_direction(str(value))
        elif name == "signature":
            signature = str(value or "").strip()
            if len(signature) > 255:
                raise InvalidPreferences("Your signature must be 255 characters or fewer.")
            preferences.signature = signature
        elif name == "gadgets":
            if value is None:
                # ``None`` restores "no explicit choice: use the defaults".
                preferences.gadgets = None
            else:
                from apps.interface.services.gadgets import validate_gadget_selection

                submitted = value if isinstance(value, (list, tuple, set)) else []
                preferences.gadgets = validate_gadget_selection(submitted)
        changed.append(name)

    if changed:
        preferences.save(update_fields=[*changed, "updated_at"])
    return preferences


def touch_recent_changes_visit(user) -> None:
    """Advance the reader's recent-changes watermark to now."""
    from django.utils import timezone

    UserPreferences.objects.filter(user=user).update(rc_last_visit=timezone.now())


def touch_watchlist_visit(user, *, seen_at=None):
    """Advance the reader's watchlist watermark and return the new instant.

    A row is created when the account has never opened preferences, so marking
    the list seen works without a prior page load. ``seen_at`` lets a caller pin
    the instant (tests and batched reads); it defaults to ``timezone.now()``.
    """
    from django.utils import timezone

    moment = seen_at or timezone.now()
    UserPreferences.objects.update_or_create(
        user=user,
        defaults={"watchlist_last_visit": moment},
    )
    return moment


def recent_changes_defaults(user) -> dict[str, Any]:
    """Return recent-changes options for ``user`` or the anonymous defaults."""
    defaults: dict[str, Any] = {
        "days": 7,
        "limit": 50,
        "hide_minor": False,
        "hide_bots": False,
        "hide_anons": False,
        "hide_patrolled": False,
        "hide_myself": False,
        "last_visit": None,
    }
    if not getattr(user, "is_authenticated", False):
        return defaults
    preferences = get_preferences(user)
    defaults.update(
        {
            "days": preferences.rc_days,
            "limit": preferences.rc_limit,
            "hide_minor": preferences.rc_hide_minor,
            "hide_bots": preferences.rc_hide_bots,
            "hide_anons": preferences.rc_hide_anons,
            "hide_patrolled": preferences.rc_hide_patrolled,
            "hide_myself": preferences.rc_hide_myself,
            "last_visit": preferences.rc_last_visit,
        }
    )
    return defaults


def watchlist_defaults(user) -> dict[str, Any]:
    """Return watchlist display options for ``user`` or the anonymous defaults."""
    defaults: dict[str, Any] = {
        "days": 7,
        "limit": 50,
        "hide_minor": False,
        "hide_bots": False,
        "last_visit": None,
    }
    if not getattr(user, "is_authenticated", False):
        return defaults
    preferences = get_preferences(user)
    defaults.update(
        {
            "days": preferences.watchlist_days,
            "limit": preferences.watchlist_limit,
            "hide_minor": preferences.watchlist_hide_minor,
            "hide_bots": preferences.watchlist_hide_bots,
            "last_visit": preferences.watchlist_last_visit,
        }
    )
    return defaults


def _sanitize_saved_filter_query(query: str) -> str:
    """Return only allow-listed filter parameters from ``query``.

    Unknown keys, blank values and the ``page``/``highlight`` controls are dropped,
    so a saved bookmark can never smuggle an unrelated query string into the next
    request. Repeated values such as multiple tags are preserved.

    Raises:
        InvalidPreferences: If the sanitized query exceeds the storage bound.
    """
    pairs = [
        (key, value[:500])
        for key, value in parse_qsl(query or "", keep_blank_values=False)
        if key in SAVED_FILTER_KEYS
    ]
    sanitized = urlencode(pairs)
    if len(sanitized) > SAVED_FILTER_MAX_LENGTH:
        raise InvalidPreferences("That filter is too long to save.")
    return sanitized


def _validate_highlight(*, field: str, pattern: str, css_class: str) -> tuple[str, str, str]:
    """Validate and normalize one optional highlight rule.

    A blank field, pattern and class mean "no highlighting". Supplying any part
    requires a known field and a non-empty pattern; a missing class falls back to
    :data:`DEFAULT_HIGHLIGHT_CLASS`. The class must be a plain CSS identifier so it
    can be placed in a template attribute safely.

    Raises:
        InvalidPreferences: If the rule is incomplete or the class is unsafe.
    """
    normalized_field = (field or "").strip().lower()
    normalized_pattern = (pattern or "").strip()
    normalized_class = (css_class or "").strip()
    if not normalized_field and not normalized_pattern and not normalized_class:
        return "", "", ""
    if normalized_field not in HIGHLIGHT_FIELDS:
        raise InvalidPreferences("Choose title, namespace or tag for a highlight rule.")
    if not normalized_pattern:
        raise InvalidPreferences("A highlight rule needs a pattern.")
    if len(normalized_pattern) > 255:
        raise InvalidPreferences("The highlight pattern must be 255 characters or fewer.")
    if not normalized_class:
        normalized_class = DEFAULT_HIGHLIGHT_CLASS
    if not _CSS_CLASS_RE.match(normalized_class):
        raise InvalidPreferences(
            "The CSS class must start with a letter, underscore or hyphen and "
            "contain only letters, digits, underscores and hyphens."
        )
    return normalized_field, normalized_pattern, normalized_class


def list_recent_changes_bookmarks(user) -> list[RecentChangesBookmark]:
    """Return the caller's saved recent-changes filters ordered by name."""
    return list(RecentChangesBookmark.objects.filter(user=user))


def get_recent_changes_bookmark(user, bookmark_id: int) -> RecentChangesBookmark | None:
    """Return one bookmark owned by ``user``, or ``None`` for another owner."""
    return RecentChangesBookmark.objects.filter(user=user, pk=bookmark_id).first()


def save_recent_changes_bookmark(
    user,
    *,
    name: str,
    query: str,
    highlight_field: str = "",
    highlight_pattern: str = "",
    highlight_css_class: str = "",
) -> RecentChangesBookmark:
    """Create or replace one named recent-changes filter for ``user``.

    Saving the same name again updates the stored query and rule, which keeps the
    bookmark list bounded without a separate edit screen.

    Raises:
        InvalidPreferences: If the name, query or highlight rule is invalid.
    """
    normalized_name = (name or "").strip()
    if not normalized_name:
        raise InvalidPreferences("Give the saved filter a name.")
    if len(normalized_name) > 100:
        raise InvalidPreferences("The saved filter name must be 100 characters or fewer.")
    sanitized_query = _sanitize_saved_filter_query(query)
    field, pattern, css_class = _validate_highlight(
        field=highlight_field,
        pattern=highlight_pattern,
        css_class=highlight_css_class,
    )
    try:
        bookmark, _created = RecentChangesBookmark.objects.update_or_create(
            user=user,
            name=normalized_name,
            defaults={
                "query": sanitized_query,
                "highlight_field": field,
                "highlight_pattern": pattern,
                "highlight_css_class": css_class,
            },
        )
    except IntegrityError as exc:
        raise InvalidPreferences("That saved filter name is already in use.") from exc
    return bookmark


def delete_recent_changes_bookmark(user, bookmark_id: int) -> bool:
    """Delete one bookmark owned by ``user`` and report whether a row was removed."""
    deleted, _counts = RecentChangesBookmark.objects.filter(user=user, pk=bookmark_id).delete()
    return bool(deleted)
