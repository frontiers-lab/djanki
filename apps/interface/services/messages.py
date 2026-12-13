"""Resolution, caching and lookup for customizable interface text.

Resolution order for a key:

1. ``Djanki:<key>/<language>`` for the active language (and its base language);
2. ``Djanki:<key>``, the language-neutral site default;
3. an explicit default passed by the caller, or the generated registry default;
4. the key itself.

Steps 1 and 2 are projection rows in :class:`~apps.interface.models.InterfaceMessage`.
Steps 3 and 4 keep the system usable before any page exists and preserve Django's
gettext translations for the English source strings that predate the namespace.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError
from django.utils import translation
from django.utils.functional import lazy
from django.utils.translation import get_language, gettext

from common.hooks import apply_filters

logger = logging.getLogger("djanki.interface")

REGISTRY_PATH = Path(__file__).resolve().parent.parent / "contracts" / "messages.json"
"""Generated key catalog; kept fresh by ``extract_interface_messages``."""

CACHE_VERSION_KEY = "djanki.interface.version"
CACHE_TTL_SECONDS = 60
"""Backstop for cross-process invalidation; writes bump the version immediately."""


@lru_cache(maxsize=1)
def message_defaults() -> dict[str, str]:
    """Return the generated ``key -> English default`` registry."""
    try:
        with REGISTRY_PATH.open(encoding="utf-8") as registry_file:
            data = json.load(registry_file)
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        logger.exception("Could not read the interface message registry")
        return {}
    if not isinstance(data, dict):
        logger.error("The interface message registry must be a JSON object")
        return {}
    return {str(key): str(value) for key, value in data.items()}


def default_for(key: str) -> str:
    """Return the registered default for ``key``, falling back to the key itself."""
    return message_defaults().get(key, key)


def normalize_language(language: str | None) -> str:
    """Normalize a language tag for cache keys and titles."""
    return (language or get_language() or settings.LANGUAGE_CODE or "").lower().replace("_", "-")


def language_chain(language: str | None) -> tuple[str, ...]:
    """Return the lookup chain: exact, base, configured variants, site default.

    MediaWiki walks a language fallback chain; Djanki derives a small one from
    ``LANGUAGES``. ``zh`` therefore reaches ``zh-hans`` when that is the configured
    variant, while unrelated tags stop at the site default.
    """
    normalized = normalize_language(language)
    chain: list[str] = []
    if normalized:
        chain.append(normalized)
        base = normalized.split("-", 1)[0]
        if base and base != normalized:
            chain.append(base)
        variants = sorted(
            {
                code.lower()
                for code, _ in getattr(settings, "LANGUAGES", [])
                if code.lower().startswith(f"{base}-")
            }
        )
        chain.extend(variants)
    chain.append("")
    return tuple(dict.fromkeys(chain))


def _cache_version() -> int:
    """Return the current cache generation, creating it on first use."""
    try:
        cached = cache.get(CACHE_VERSION_KEY, 0)
        return int(cached)
    except (TypeError, ValueError):
        return 0


def cache_generation() -> int:
    """Return the current interface cache generation.

    Other interface-derived caches (the parsed ``Djanki:Sidebar`` navigation)
    include this value in their keys, so a write that bumps the generation also
    invalidates them without a second invalidation hook.
    """
    return _cache_version()


def invalidate_interface_cache() -> None:
    """Start a new cache generation so every worker reloads overrides."""
    try:
        cache.incr(CACHE_VERSION_KEY)
    except ValueError:
        cache.set(CACHE_VERSION_KEY, time.time_ns(), None)
    except Exception:  # pragma: no cover - cache backend failure must not break writes
        logger.exception("Could not invalidate the interface message cache")


def clear_interface_cache() -> None:
    """Jump to a unique generation. Intended for tests and maintenance.

    Deleting the counter would restart at zero and could collide with data cached
    under an earlier generation, which is exactly the staleness this avoids.
    """
    try:
        cache.set(CACHE_VERSION_KEY, time.time_ns(), None)
    except Exception:  # pragma: no cover - defensive
        logger.exception("Could not clear the interface message cache")


def overrides_for(language: str | None = None) -> dict[str, str]:
    """Return all overrides visible to ``language`` as a ``key -> text`` map.

    One query loads the exact language, its base language and the site default;
    rows are overlaid from least to most specific so the most specific page wins.
    """
    normalized = normalize_language(language)
    cache_key = f"djanki.interface.{_cache_version()}.{normalized or 'default'}"
    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        return cached

    chain = language_chain(normalized)
    try:
        rows = list(
            _model()
            .objects.filter(language__in=chain)
            .values_list(
                "language",
                "key",
                "text",
            )
        )
    except DatabaseError:
        # Before the table exists (health checks, early migrations) there is
        # nothing to override; rendering must still work.
        logger.debug("Interface message table is not available yet", exc_info=True)
        return {}

    result: dict[str, str] = {}
    by_language: dict[str, dict[str, str]] = {language: {} for language in chain}
    for row_language, key, text in rows:
        by_language.setdefault(row_language, {})[key] = text
    for language in reversed(chain):  # least specific first
        result.update(by_language.get(language, {}))

    cache.set(cache_key, result, CACHE_TTL_SECONDS)
    return result


def _model():
    """Import the model lazily so startup without migrations stays harmless."""
    from apps.interface.models import InterfaceMessage

    return InterfaceMessage


def site_default_overrides() -> dict[str, str]:
    """Return only the language-neutral overrides (``Djanki:<key>``).

    Site assets such as ``Common.css`` are injected for every language, so they
    must not follow the per-language fallback chain. This is also why an explicit
    empty language cannot be passed through :func:`overrides_for`: there, an empty
    value means "use the active language".
    """
    cache_key = f"djanki.interface.{_cache_version()}.site-default"
    cached = cache.get(cache_key)
    if isinstance(cached, dict):
        return cached

    try:
        rows = _model().objects.filter(language="").values_list("key", "text")
        result = dict(rows)
    except DatabaseError:
        logger.debug("Interface message table is not available yet", exc_info=True)
        return {}

    cache.set(cache_key, result, CACHE_TTL_SECONDS)
    return result


def translate_default(text: str, language: str | None) -> str:
    """Translate an English default using the requested language."""
    context = translation.override(language) if language else nullcontext()
    with context:
        return gettext(text)


def interpolate(text: str, params: dict[str, Any] | None) -> str:
    """Fill ``%(name)s`` placeholders and MediaWiki-style ``$1``/``$name`` tokens.

    Bad placeholders are reported and the raw text is returned rather than raising:
    an interface override written by a non-programmer must not break page rendering.
    """
    if not params:
        return text
    values = {str(key): value for key, value in params.items()}
    try:
        if "%(" in text:
            text = text % values
        for index, value in enumerate(values.values(), start=1):
            text = text.replace(f"${index}", str(value))
        for name, value in values.items():
            text = text.replace(f"${name}", str(value))
    except (KeyError, TypeError, ValueError):
        logger.warning("Could not interpolate interface text %r with %r", text, values)
    return text


def resolve_interface_text(
    key: str,
    *,
    default: str | None = None,
    language: str | None = None,
    params: dict[str, Any] | None = None,
) -> str:
    """Resolve one interface key to display text.

    The ``interface.text`` filter runs last, so a plugin can add formatting,
    analytics or a per-user experiment without owning the storage layer.
    """
    normalized = normalize_language(language)
    overrides = overrides_for(normalized)
    if key in overrides:
        text = overrides[key]
    else:
        text = translate_default(default if default is not None else default_for(key), normalized)
    text = interpolate(text, params)
    filtered = apply_filters(
        "interface.text",
        text,
        key=key,
        language=normalized,
        params=params or {},
    )
    return str(filtered)


def ui(key: str, default: str | None = None, **params: Any) -> str:
    """Python-side convenience wrapper equivalent to ``{% ui %}``."""
    return resolve_interface_text(key, default=default, params=params)


ui_lazy: Callable[..., str] = lazy(ui, str)
"""Lazy :func:`ui` for form labels, where the language is not known at import time."""


def site_asset(key: str, default: str = "") -> str:
    """Return a language-neutral site asset such as ``Common.css``.

    Assets are intentionally not translated and not passed through the text filter;
    they are injected as trusted CSS/JS by the base template. Only the site-default
    page is consulted, never a ``Djanki:<key>/<language>`` subpage.
    """
    return site_default_overrides().get(key, default)


__all__ = [
    "CACHE_TTL_SECONDS",
    "CACHE_VERSION_KEY",
    "REGISTRY_PATH",
    "cache_generation",
    "clear_interface_cache",
    "default_for",
    "invalidate_interface_cache",
    "interpolate",
    "language_chain",
    "message_defaults",
    "normalize_language",
    "overrides_for",
    "resolve_interface_text",
    "site_asset",
    "site_default_overrides",
    "translate_default",
    "ui",
    "ui_lazy",
]
