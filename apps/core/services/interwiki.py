"""Interwiki prefix registry and URL resolution (ADR 0048).

The registry is site configuration, so every write requires
``core.edit_interface`` and is recorded in the unified operation log. Reads and
rendering use a process-wide cached prefix map; a write invalidates it so the next
render sees the new mapping.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import quote, urlsplit

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import QuerySet

from apps.core.exceptions import ContentValidationError
from apps.core.hooks import dispatch_hook
from apps.core.models.interwiki import LANGUAGE_PATTERN, PREFIX_PATTERN, InterwikiPrefix
from apps.core.permissions import require

INTERWIKI_CACHE_KEY = "djanki:interwiki:map:v1"
"""Cache key for the normalized ``prefix -> url_template`` renderer map."""

_PREFIX_RE = re.compile(PREFIX_PATTERN)
_LANGUAGE_RE = re.compile(LANGUAGE_PATTERN)
_URL_PLACEHOLDER = "DjankiInterwikiTarget"
"""Sample replacement used to validate the URL template's shape."""


def validate_interwiki_prefix(prefix: str) -> str:
    """Validate and normalize an interwiki prefix.

    Args:
        prefix: User-supplied prefix.

    Returns:
        The trimmed prefix, preserving the stored display case.

    Raises:
        ContentValidationError: If the prefix is not 1-64 ASCII letters, digits,
            underscores or hyphens.
    """
    if not isinstance(prefix, str):
        raise ContentValidationError("Interwiki prefixes must be strings")
    value = prefix.strip()
    if not _PREFIX_RE.fullmatch(value):
        raise ContentValidationError(
            "Interwiki prefixes must be 1-64 ASCII letters, digits, underscores or hyphens"
        )
    return value


def validate_interwiki_language(language: str) -> str:
    """Validate and normalize the optional registry language tag.

    Args:
        language: User-supplied language code, or an empty string.

    Returns:
        The trimmed language tag.

    Raises:
        ContentValidationError: If the value contains unsafe characters.
    """
    if not isinstance(language, str):
        raise ContentValidationError("The interwiki language must be a string")
    value = language.strip()
    if not _LANGUAGE_RE.fullmatch(value):
        raise ContentValidationError(
            "The interwiki language must be at most 16 ASCII letters, digits or hyphens"
        )
    return value


def validate_interwiki_url_template(url_template: str) -> str:
    """Validate an absolute http(s) URL template containing ``$1``.

    Args:
        url_template: User-supplied URL template.

    Returns:
        The trimmed template.

    Raises:
        ContentValidationError: If ``$1`` is missing, the scheme is not http(s), the
            URL has no host, or the value contains whitespace or control characters.
    """
    if not isinstance(url_template, str):
        raise ContentValidationError("The interwiki URL template must be a string")
    value = url_template.strip()
    if "$1" not in value:
        raise ContentValidationError("The interwiki URL template must contain $1")
    if any(character.isspace() for character in value) or any(
        ord(character) < 32 for character in value
    ):
        raise ContentValidationError("The interwiki URL template must not contain whitespace")
    sample = value.replace("$1", _URL_PLACEHOLDER)
    try:
        parsed = urlsplit(sample)
    except ValueError as exc:
        raise ContentValidationError("The interwiki URL template is not a valid URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ContentValidationError("The interwiki URL template must be an absolute http(s) URL")
    return value


def list_interwiki_prefixes() -> QuerySet[InterwikiPrefix]:
    """Return every registered prefix ordered by its display prefix."""
    return InterwikiPrefix.objects.all()


def get_interwiki_prefix(prefix: str) -> InterwikiPrefix | None:
    """Return the registry row for ``prefix`` using a case-insensitive match."""
    value = (prefix or "").strip()
    if not value:
        return None
    return InterwikiPrefix.objects.filter(prefix__iexact=value).first()


def _build_render_map() -> dict[str, str]:
    """Build the normalized renderer map from the database."""
    return {
        row.prefix.casefold(): row.url_template
        for row in InterwikiPrefix.objects.all().only("prefix", "url_template")
    }


def interwiki_render_map() -> Mapping[str, str]:
    """Return the cached ``lower-case prefix -> URL template`` lookup.

    The renderer gets a plain mapping and never touches the database itself. Writes
    through this module invalidate the cache; the value is otherwise immutable site
    configuration, so it is cached without a timeout.
    """
    cached = cache.get(INTERWIKI_CACHE_KEY)
    if isinstance(cached, dict):
        return cached
    mapping = _build_render_map()
    cache.set(INTERWIKI_CACHE_KEY, mapping, timeout=None)
    return mapping


def _invalidate_cache() -> None:
    """Drop the cached renderer map after a registry write."""
    cache.delete(INTERWIKI_CACHE_KEY)


def invalidate_interwiki_cache() -> None:
    """Drop the cached renderer map (Special:Purge and maintenance)."""
    _invalidate_cache()


def get_interwiki_template(prefix: str) -> str | None:
    """Return the URL template registered for ``prefix``, or ``None``.

    Lookup is case-insensitive and uses the cached renderer map.
    """
    if not prefix:
        return None
    return interwiki_render_map().get(prefix.strip().casefold())


def resolve_interwiki_url(prefix: str, target: str) -> str | None:
    """Resolve ``prefix:target`` to an absolute URL.

    The target is trimmed, spaces become underscores, and every other reserved
    character is URL-quoted while ``/`` stays a path separator.

    Args:
        prefix: Registered interwiki prefix.
        target: Page title after the prefix, optionally with a fragment.

    Returns:
        The resolved URL, or ``None`` when the prefix is unknown or the target is
        empty.
    """
    template = get_interwiki_template(prefix)
    if template is None:
        return None
    value = (target or "").strip()
    if not value:
        return None
    page, separator, fragment = value.partition("#")
    page = page.strip()
    if not page:
        return None
    url = template.replace("$1", quote(page.replace(" ", "_"), safe="/"))
    if separator and fragment:
        url = f"{url}#{quote(fragment, safe='')}"
    return url


def _record(actor, event: str, row: InterwikiPrefix, *, details: dict | None = None) -> None:
    """Emit one unified operation-log event for an interwiki write."""
    dispatch_hook(
        "operation",
        event=event,
        target_type="interwiki",
        target_id=row.pk,
        actor=actor,
        target_title=row.prefix,
        reason="",
        details={
            "prefix": row.prefix,
            "url_template": row.url_template,
            "is_local": row.is_local,
            "language": row.language,
            **(details or {}),
        },
    )


def add_interwiki_prefix(
    *,
    prefix: str,
    url_template: str,
    actor,
    is_local: bool = False,
    language: str = "",
) -> InterwikiPrefix:
    """Register a new interwiki prefix.

    Args:
        prefix: Unique prefix (case-insensitive).
        url_template: Absolute http(s) URL containing ``$1``.
        actor: The account performing the write.
        is_local: Whether the prefix points at this wiki (metadata only).
        language: Optional language code.

    Raises:
        PermissionDenied: If ``actor`` lacks ``core.edit_interface``.
        ContentValidationError: If the prefix or URL is invalid, or the prefix
            already exists.
    """
    require(actor, "edit_interface")
    value = validate_interwiki_prefix(prefix)
    template = validate_interwiki_url_template(url_template)
    lang = validate_interwiki_language(language)
    with transaction.atomic():
        if InterwikiPrefix.objects.filter(prefix__iexact=value).exists():
            raise ContentValidationError(f"Interwiki prefix {value!r} already exists")
        try:
            row = InterwikiPrefix.objects.create(
                prefix=value,
                url_template=template,
                is_local=bool(is_local),
                language=lang,
            )
        except IntegrityError as exc:
            raise ContentValidationError(f"Interwiki prefix {value!r} already exists") from exc
        _record(actor, "interwiki.added", row)
        _invalidate_cache()
    return row


def update_interwiki_prefix(
    prefix: str,
    *,
    actor,
    url_template: str | None = None,
    is_local: bool | None = None,
    language: str | None = None,
) -> InterwikiPrefix:
    """Update an existing interwiki prefix.

    ``prefix`` itself is the lookup key and is not renamed; pass a new prefix via
    delete plus add when a rename is intended. ``None`` leaves a field unchanged.

    Raises:
        PermissionDenied: If ``actor`` lacks ``core.edit_interface``.
        ContentValidationError: If the prefix is unknown or a supplied value is
            invalid.
    """
    require(actor, "edit_interface")
    value = validate_interwiki_prefix(prefix)
    template = validate_interwiki_url_template(url_template) if url_template is not None else None
    lang = validate_interwiki_language(language) if language is not None else None
    with transaction.atomic():
        row = InterwikiPrefix.objects.select_for_update().filter(prefix__iexact=value).first()
        if row is None:
            raise ContentValidationError(f"Interwiki prefix {value!r} does not exist")
        changed: list[str] = []
        if template is not None and row.url_template != template:
            row.url_template = template
            changed.append("url_template")
        if is_local is not None and row.is_local != bool(is_local):
            row.is_local = bool(is_local)
            changed.append("is_local")
        if lang is not None and row.language != lang:
            row.language = lang
            changed.append("language")
        if changed:
            row.save(update_fields=[*changed, "updated_at"])
        _record(
            actor,
            "interwiki.updated",
            row,
            details={"changed": changed},
        )
        _invalidate_cache()
    return row


def delete_interwiki_prefix(prefix: str, *, actor) -> None:
    """Delete a registered interwiki prefix.

    Raises:
        PermissionDenied: If ``actor`` lacks ``core.edit_interface``.
        ContentValidationError: If the prefix is unknown.
    """
    require(actor, "edit_interface")
    value = validate_interwiki_prefix(prefix)
    with transaction.atomic():
        row = InterwikiPrefix.objects.select_for_update().filter(prefix__iexact=value).first()
        if row is None:
            raise ContentValidationError(f"Interwiki prefix {value!r} does not exist")
        snapshot = {"prefix": row.prefix, "url_template": row.url_template}
        _record(actor, "interwiki.deleted", row, details=snapshot)
        row.delete()
        _invalidate_cache()


__all__ = [
    "INTERWIKI_CACHE_KEY",
    "add_interwiki_prefix",
    "delete_interwiki_prefix",
    "get_interwiki_prefix",
    "get_interwiki_template",
    "interwiki_render_map",
    "list_interwiki_prefixes",
    "resolve_interwiki_url",
    "update_interwiki_prefix",
    "validate_interwiki_language",
    "validate_interwiki_prefix",
    "validate_interwiki_url_template",
]
