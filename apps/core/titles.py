"""Title normalization shared by services, URLs and the API.

Normalization is done in Python rather than with database collation so SQLite and
PostgreSQL behave identically.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from apps.core.exceptions import InvalidTitle
from apps.core.namespaces import (
    MAIN,
    NamespaceDefinition,
    namespace_name,
    namespace_registry,
)

FORBIDDEN_CHARS = set("#<>[]|{}")
MAX_TITLE_CHARS = 255
MAX_TITLE_BYTES = 255


def render_title_key(raw: str) -> str:
    """Return the renderer's namespace-less existence key for a link target.

    The key removes a leading colon and any ``#fragment``, folds underscores to
    spaces, collapses whitespace and lower-cases the result. It deliberately does
    not split namespaces: the renderer cannot know the site registry, so callers
    resolve each source target with :func:`normalize_title` and add this key for
    the targets that exist.
    """
    value = (raw or "").strip()
    if value.startswith(":"):
        value = value[1:].strip()
    value = value.split("#", 1)[0].strip()
    value = " ".join(value.replace("_", " ").split())
    return value.lower()


@dataclass(frozen=True)
class NormalizedTitle:
    """A namespace, a display title and a normalized uniqueness key."""

    namespace: int
    display: str
    key: str

    @property
    def full_title(self) -> str:
        """Return the namespace-prefixed display title."""
        prefix = namespace_name(self.namespace)
        return f"{prefix}:{self.display}" if prefix else self.display


def _split_namespace(
    raw: str, default_namespace: int, registry: dict[int, NamespaceDefinition]
) -> tuple[int, str]:
    if raw.startswith(":"):
        return MAIN, raw[1:]
    # Underscores and spaces are interchangeable in namespace prefixes
    # ("User_talk:Foo" == "User talk:Foo"), so match on the folded form. Aliases
    # such as ``MediaWiki:`` are scanned alongside canonical names and resolve to
    # the same namespace ID; the caller later displays the canonical name.
    folded = raw.casefold().replace("_", " ")
    prefixes = sorted(
        (
            (f"{label.casefold().replace('_', ' ')}:", number)
            for number, definition in registry.items()
            for label in (definition["name"], *definition["aliases"])
            if label
        ),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for prefix, number in prefixes:
        if folded.startswith(prefix):
            return number, raw[raw.find(":") + 1 :]
    return default_namespace, raw


def normalize_title(raw: str, namespace: int | None = None) -> NormalizedTitle:
    """Normalize a raw title.

    Args:
        raw: User-supplied title, optionally with a known namespace prefix.
        namespace: Default namespace when the title has no prefix.

    Raises:
        InvalidTitle: If the title is empty, contains forbidden characters, or is too
            long in characters or UTF-8 bytes.
    """
    if not isinstance(raw, str):
        raise InvalidTitle("Title must be a string")
    raw = raw.strip()
    if not raw:
        raise InvalidTitle("Title must not be empty")

    default_namespace = MAIN if namespace is None else namespace
    registry = namespace_registry()
    namespace_value, title = _split_namespace(raw, default_namespace, registry)

    title = unicodedata.normalize("NFC", title).replace("_", " ")
    title = " ".join(title.split())
    if not title:
        raise InvalidTitle("Title must not be empty")
    if any(char in FORBIDDEN_CHARS for char in title):
        raise InvalidTitle("Title contains a forbidden character")
    if any(ord(char) < 32 for char in title):
        raise InvalidTitle("Title contains a control character")

    definition = registry.get(namespace_value)
    if definition is not None and definition["case"] == "first-letter" and title:
        title = title[0].upper() + title[1:]

    key = unicodedata.normalize("NFC", title).casefold()
    if len(key) > MAX_TITLE_CHARS:
        raise InvalidTitle("Title is too long")
    if len(key.encode("utf-8")) > MAX_TITLE_BYTES:
        raise InvalidTitle("Title is too long in UTF-8 bytes")

    return NormalizedTitle(namespace=namespace_value, display=title, key=key)
