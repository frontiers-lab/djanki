"""Interface text-direction resolution for right-to-left layouts.

The browser layout follows the active interface language unless the reader
chooses an explicit override in Preferences or previews one with a query
parameter. This module has no Django model imports, so request handling,
middleware and unit tests can resolve a direction without loading the ORM.

Translation catalogues and text direction are deliberately separate concerns:
adding an RTL language to ``settings.LANGUAGES`` would advertise a language whose
interface strings fall back to English. A site validates an RTL catalogue first,
then adds the code; the direction helpers already recognise every common RTL
language and need no further change.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - keeps runtime imports light
    from django.http import HttpRequest

RTL_LANGUAGE_CODES = frozenset(
    {"ar", "arc", "ckb", "dv", "fa", "he", "khw", "ks", "ku", "ps", "sd", "ug", "ur", "yi"}
)
"""Primary language subtags written right-to-left."""

TEXT_DIRECTIONS = frozenset({"ltr", "rtl"})
"""Values an explicit interface override may take."""

DIRECTION_PARAM = "text_direction"
"""Query parameter that previews a direction for the current response.

The parameter is a development and review aid, not a stored preference. Add
``?text_direction=rtl`` to any URL to see the mirrored shell without changing
``settings.LANGUAGES`` or the reader's account.
"""


def normalize_direction(value: Any) -> str:
    """Return ``ltr``, ``rtl`` or an empty string for automatic/invalid input."""
    if value is None:
        return ""
    normalized = str(value).strip().lower().replace("_", "-")
    return normalized if normalized in TEXT_DIRECTIONS else ""


def is_rtl_language(code: Any) -> bool:
    """Return whether ``code`` is written right-to-left.

    Only the primary subtag matters, so ``ar-EG``, ``ar_EG`` and ``he`` are all
    right-to-left. Unknown or empty codes are left-to-right.
    """
    if not code:
        return False
    primary = str(code).strip().lower().replace("_", "-").split("-", 1)[0]
    return primary in RTL_LANGUAGE_CODES


def direction_for_language(code: Any) -> str:
    """Return ``rtl`` or ``ltr`` for an interface language code."""
    return "rtl" if is_rtl_language(code) else "ltr"


def resolve_direction(language: Any, override: Any = None) -> str:
    """Return a valid explicit override, otherwise the language's direction."""
    normalized = normalize_direction(override)
    if normalized:
        return normalized
    return direction_for_language(language)


def direction_for_request(request: "HttpRequest | None", language: Any = None) -> str:
    """Resolve the direction for one request.

    Resolution order is the ``?text_direction=ltr|rtl`` preview parameter, the
    override copied to the session as ``_text_direction`` (written from the
    preference at sign-in and on save), then ``language`` (the active interface
    language, which already reflects the language cookie and ``Accept-Language``
    through ``LocaleMiddleware``). The preview parameter is not persisted; the
    preference is.
    """
    if request is None:
        return direction_for_language(language)
    parameters = getattr(request, "GET", None) or {}
    preview = normalize_direction(parameters.get(DIRECTION_PARAM))
    if preview:
        return preview
    session = getattr(request, "session", None)
    if session is not None:
        stored = normalize_direction(_session_value(session, "_text_direction"))
        if stored:
            return stored
    return direction_for_language(language)


def _session_value(session: Any, key: str) -> str:
    """Return a session string value, tolerating a backend that refuses reads."""
    try:
        value = session.get(key)
    except Exception:  # pragma: no cover - defensive for exotic session backends
        return ""
    return value if isinstance(value, str) else ""


__all__ = [
    "DIRECTION_PARAM",
    "RTL_LANGUAGE_CODES",
    "TEXT_DIRECTIONS",
    "direction_for_language",
    "direction_for_request",
    "is_rtl_language",
    "normalize_direction",
    "resolve_direction",
]
