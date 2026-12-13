"""Read and validate per-user preferences."""

from __future__ import annotations

from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings

from apps.user.exceptions import InvalidPreferences
from apps.user.models import UserPreferences

MAX_DAYS = 3650
MAX_ROWS = 500
"""Bounds shared by recent changes and the watchlist."""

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

TEXT_FIELDS = frozenset({"language", "timezone", "signature"})

EDITABLE_FIELDS = BOOLEAN_FIELDS | frozenset(BOUNDED_FIELDS) | TEXT_FIELDS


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
        elif name == "signature":
            signature = str(value or "").strip()
            if len(signature) > 255:
                raise InvalidPreferences("Your signature must be 255 characters or fewer.")
            preferences.signature = signature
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
