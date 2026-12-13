"""Built-in namespace definitions and the configurable namespace registry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class NamespaceDefinition(TypedDict):
    """One namespace registry entry: canonical name, case rule and aliases."""

    name: str
    case: str
    aliases: tuple[str, ...]


MAIN = 0
TALK = 1
USER = 2
USER_TALK = 3
PROJECT = 4
PROJECT_TALK = 5
FILE = 6
FILE_TALK = 7
MEDIAWIKI = 8
MEDIAWIKI_TALK = 9
TEMPLATE = 10
TEMPLATE_TALK = 11
HELP = 12
HELP_TALK = 13
CATEGORY = 14
CATEGORY_TALK = 15
MODULE = 828
MODULE_TALK = 829

NAMESPACE_NAMES = {
    MAIN: "",
    TALK: "Talk",
    USER: "User",
    USER_TALK: "User talk",
    PROJECT: "Project",
    PROJECT_TALK: "Project talk",
    FILE: "File",
    FILE_TALK: "File talk",
    MEDIAWIKI: "Djanki",
    MEDIAWIKI_TALK: "Djanki talk",
    TEMPLATE: "Template",
    TEMPLATE_TALK: "Template talk",
    HELP: "Help",
    HELP_TALK: "Help talk",
    CATEGORY: "Category",
    CATEGORY_TALK: "Category talk",
    MODULE: "Module",
    MODULE_TALK: "Module talk",
}

# Namespaces whose first letter is case-insensitive by default.
FIRST_LETTER_CASE_NAMESPACES = {MAIN, PROJECT, TEMPLATE, HELP, CATEGORY, MODULE}

NAMESPACE_ALIASES: dict[int, tuple[str, ...]] = {
    MEDIAWIKI: ("MediaWiki",),
    MEDIAWIKI_TALK: ("MediaWiki talk",),
}
"""Compatibility aliases accepted while parsing titles but never displayed.

Namespace 8 and 9 used to be called ``MediaWiki``/``MediaWiki talk``. Titles and
imports using those prefixes must keep resolving, but canonical display is
``Djanki``/``Djanki talk`` (ADR 0055), so the aliases are intentionally separate
from :data:`NAMESPACE_NAMES`.
"""


def _validate_label(label: object, field: str) -> str:
    """Validate one namespace name or alias and return it unchanged.

    Raises:
        ImproperlyConfigured: If the label is not a trimmed, non-empty string or
            contains a colon or control character.
    """
    if not isinstance(label, str) or not label.strip() or label != label.strip():
        raise ImproperlyConfigured(f"{field} must be a non-empty, trimmed string")
    if ":" in label or any(ord(char) < 32 for char in label):
        raise ImproperlyConfigured(f"{field} contains an invalid character")
    return label


def namespace_registry() -> dict[int, NamespaceDefinition]:
    """Return built-in namespace definitions merged with settings overrides.

    ``DJANKI_NAMESPACES`` maps namespace IDs to ``{"name": ..., "case": ...}``
    entries. An optional ``aliases`` list accepts extra prefixes for the same
    namespace without changing its canonical display name. Existing configs that
    define exactly ``name`` and ``case`` keep working unchanged.

    Raises:
        ImproperlyConfigured: If a configured namespace entry is malformed or
            conflicts with another namespace name or alias.
    """
    registry: dict[int, NamespaceDefinition] = {
        namespace: {
            "name": name,
            "case": (
                "first-letter" if namespace in FIRST_LETTER_CASE_NAMESPACES else "case-sensitive"
            ),
            "aliases": NAMESPACE_ALIASES.get(namespace, ()),
        }
        for namespace, name in NAMESPACE_NAMES.items()
    }
    configured = getattr(settings, "DJANKI_NAMESPACES", {})
    if not isinstance(configured, Mapping):
        raise ImproperlyConfigured("DJANKI_NAMESPACES must be a mapping")

    for namespace, definition in configured.items():
        if isinstance(namespace, bool) or not isinstance(namespace, int) or namespace < 0:
            raise ImproperlyConfigured("DJANKI_NAMESPACES keys must be non-negative integers")
        if not isinstance(definition, Mapping):
            raise ImproperlyConfigured(f"DJANKI_NAMESPACES[{namespace}] must be a mapping")
        if set(definition) not in ({"name", "case"}, {"name", "case", "aliases"}):
            raise ImproperlyConfigured(
                f"DJANKI_NAMESPACES[{namespace}] must define 'name' and 'case', "
                "optionally with 'aliases'"
            )

        name = definition["name"]
        case = definition["case"]
        if namespace == MAIN and name:
            raise ImproperlyConfigured("The main namespace name must be empty")
        if (
            not isinstance(name, str)
            or (namespace != MAIN and not name.strip())
            or name != name.strip()
        ):
            raise ImproperlyConfigured(
                f"DJANKI_NAMESPACES[{namespace}].name must be a non-empty, " "trimmed string"
            )
        if ":" in name or any(ord(char) < 32 for char in name):
            raise ImproperlyConfigured(
                f"DJANKI_NAMESPACES[{namespace}].name contains an invalid character"
            )
        if not isinstance(case, str) or case not in {"first-letter", "case-sensitive"}:
            raise ImproperlyConfigured(
                f"DJANKI_NAMESPACES[{namespace}].case must be 'first-letter' " "or 'case-sensitive'"
            )

        default_aliases = registry[namespace]["aliases"] if namespace in registry else ()
        raw_aliases = definition.get("aliases", default_aliases)
        if isinstance(raw_aliases, str) or not isinstance(raw_aliases, (list, tuple)):
            raise ImproperlyConfigured(
                f"DJANKI_NAMESPACES[{namespace}].aliases must be a list of strings"
            )
        aliases = tuple(
            _validate_label(alias, f"DJANKI_NAMESPACES[{namespace}].aliases")
            for alias in raw_aliases
        )
        registry[namespace] = {"name": name, "case": case, "aliases": aliases}

    labels: dict[str, str] = {}
    for definition in registry.values():
        for label in (definition["name"], *definition["aliases"]):
            folded = label.casefold().replace("_", " ")
            if not folded:
                continue
            if folded in labels:
                raise ImproperlyConfigured(
                    f"Namespace name or alias {label!r} is configured more than once"
                )
            labels[folded] = label
    return registry


def namespace_name(namespace: int) -> str:
    """Return the canonical display name for a namespace, or empty for main."""
    definition = namespace_registry().get(namespace)
    return definition["name"] if definition is not None else ""


def namespace_aliases(namespace: int) -> tuple[str, ...]:
    """Return the accepted alias labels for a namespace, excluding its name."""
    definition = namespace_registry().get(namespace)
    return definition["aliases"] if definition is not None else ()


def namespace_case(namespace: int) -> str:
    """Return the case rule for a namespace: ``first-letter`` or ``case-sensitive``."""
    definition = namespace_registry().get(namespace)
    return definition["case"] if definition is not None else "case-sensitive"


def is_known_namespace(namespace: int) -> bool:
    """Return whether ``namespace`` exists in the configured registry."""
    return namespace in namespace_registry()


def namespaces_info() -> list[dict]:
    """Return registry entries for the API, including talk IDs and aliases.

    Even namespace IDs are paired with the next odd ID when both entries are
    registered. ``aliases`` lists compatibility prefixes that parse to the same
    namespace; the canonical ``name`` is what the UI displays.
    """
    entries: list[dict] = []
    registry = namespace_registry()
    for namespace in sorted(registry):
        talk = namespace + 1 if namespace % 2 == 0 and namespace + 1 in registry else None
        entries.append(
            {
                "id": namespace,
                "name": registry[namespace]["name"],
                "case": registry[namespace]["case"],
                "aliases": list(registry[namespace]["aliases"]),
                "talk_namespace_id": talk,
            }
        )
    return entries
