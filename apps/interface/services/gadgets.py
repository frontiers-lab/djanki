"""Gadget definitions published as JSON pages in the ``Djanki`` namespace.

A gadget is a page ``Djanki:Gadget-<name>`` whose main slot is a JSON object::

    {
      "title": "Wikitext highlighter",
      "description": "Adds syntax highlighting to the editor.",
      "scripts": ["Djanki:Gadget-highlighter.js"],
      "styles": ["Djanki:Gadget-highlighter.css"],
      "default": true,
      "targets": ["desktop"]
    }

The referenced script and style pages are themselves namespace-8 pages and are
injected as trusted CSS/JS in the page shell, exactly like ``Djanki:Common.css``
and ``Djanki:Common.js``. Definitions are parsed and validated once per cache
generation; a write to any interface page bumps that generation through
:mod:`apps.interface.services.projection`, so editors see changes immediately.

Selection model
---------------

``default: true`` gadgets are enabled for every reader without a preference
row. An authenticated user who saves the Preferences "Gadgets" section stores
the complete set of enabled gadget page names, so defaults can also be turned
off. ``None`` (the column default) means "no explicit choice yet: use defaults".
Downloads target ``desktop`` unless the ``targets`` list says otherwise; the
request's user agent picks the active target set.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace

from django.core.cache import cache
from django.db import DatabaseError

from apps.core.constants import SlotRole
from apps.core.exceptions import InvalidTitle, RevisionStateError
from apps.core.models.page import Page
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import MEDIAWIKI
from apps.core.selectors import active_primary_bindings_prefetch
from apps.core.services.revisions import get_revision_state
from apps.core.titles import normalize_title
from apps.interface.constants import GADGET_ASSET_SUFFIXES, GADGET_PREFIX

logger = logging.getLogger("djanki.interface")

GADGET_TARGETS = ("desktop", "mobile")
"""Accepted values for the optional ``targets`` field."""

DEFAULT_TARGETS = ("desktop",)
"""Target set used when a definition omits ``targets``."""

GADGET_CACHE_VERSION_KEY = "djanki.gadgets.version"
GADGET_CACHE_TTL_SECONDS = 60
"""Backstop for cross-process invalidation; writes bump the generation."""

MAX_GADGETS = 200
"""Upper bound on discovered definitions per request, to bound work."""


@dataclass(frozen=True)
class GadgetDefinition:
    """One parsed and validated gadget definition.

    ``errors`` is non-empty when the JSON was unreadable, a field was invalid,
    or a referenced asset page is missing or hidden. An invalid definition is
    still returned by :func:`gadget_definitions` so ``Special:Gadgets`` can show
    what to fix, but it never reaches the page shell or user preferences.
    """

    name: str
    """Canonical definition page title, e.g. ``Gadget-highlighter``."""

    title: str
    description: str
    scripts: tuple[str, ...]
    styles: tuple[str, ...]
    default: bool
    targets: tuple[str, ...]
    script_text: str = ""
    """Concatenated main-slot text of the resolved script pages."""

    style_text: str = ""
    """Concatenated main-slot text of the resolved style pages."""

    errors: tuple[str, ...] = ()

    @property
    def valid(self) -> bool:
        """Return whether the definition parsed completely and its assets exist."""
        return not self.errors


def _empty_definition(name: str, errors: Iterable[str]) -> GadgetDefinition:
    """Return a placeholder definition carrying parse errors."""
    return GadgetDefinition(
        name=name,
        title=name,
        description="",
        scripts=(),
        styles=(),
        default=False,
        targets=DEFAULT_TARGETS,
        errors=tuple(errors),
    )


def _string_list(value: object, field: str, errors: list[str]) -> tuple[str, ...]:
    """Return a validated tuple of non-empty strings for one JSON list field."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        errors.append(f"{field} must be a list of strings")
        return ()
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{field} entries must be non-empty strings")
            continue
        result.append(item.strip())
    return tuple(dict.fromkeys(result))


def parse_gadget_definition(name: str, text: str) -> GadgetDefinition:
    """Parse the JSON main slot of a gadget definition page.

    Parsing is deliberately total: malformed JSON or invalid fields produce a
    definition whose ``errors`` explains the problem instead of raising, so one
    broken gadget cannot break the whole registry or a special page.
    """
    if not name.startswith(GADGET_PREFIX) or name == GADGET_PREFIX:
        return _empty_definition(name, [f"The page title must start with {GADGET_PREFIX}"])
    try:
        data = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        detail = getattr(exc, "msg", "not valid JSON")
        return _empty_definition(name, [f"Invalid JSON: {detail}"])
    if not isinstance(data, dict):
        return _empty_definition(name, ["The definition must be a JSON object"])

    errors: list[str] = []
    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append("title must be a non-empty string")
        title = name
    else:
        title = title.strip()

    description = data.get("description", "")
    if not isinstance(description, str):
        errors.append("description must be a string")
        description = ""

    scripts = _string_list(data.get("scripts", []), "scripts", errors)
    styles = _string_list(data.get("styles", []), "styles", errors)
    if not scripts and not styles:
        errors.append("A gadget must define at least one script or style")

    default = data.get("default", False)
    if not isinstance(default, bool):
        errors.append("default must be a boolean")
        default = False

    targets = _string_list(data.get("targets", list(DEFAULT_TARGETS)), "targets", errors)
    if not targets:
        errors.append("targets must name at least one target")
        targets = DEFAULT_TARGETS
    unknown = sorted(set(targets) - set(GADGET_TARGETS))
    if unknown:
        errors.append(f"Unknown target(s): {', '.join(unknown)}")

    return GadgetDefinition(
        name=name,
        title=title,
        description=description,
        scripts=scripts,
        styles=styles,
        default=default,
        targets=tuple(targets),
        errors=tuple(errors),
    )


def _normalized_asset_title(raw: str) -> tuple[str, tuple[str, ...]]:
    """Return ``(normalized full title, errors)`` for one script/style reference.

    References may use the canonical ``Djanki:`` prefix or the legacy
    ``MediaWiki:`` alias; both resolve to namespace ID 8. A reference without a
    namespace prefix defaults to namespace 8 as well.
    """
    try:
        normalized = normalize_title(raw, namespace=MEDIAWIKI)
    except InvalidTitle as exc:
        return raw, (f"{raw!r} is not a valid title: {exc}",)
    if normalized.namespace != MEDIAWIKI:
        return raw, (f"{raw!r} is not in the {MEDIAWIKI} namespace",)
    return normalized.full_title, ()


def _asset_text(full_title: str) -> tuple[str, tuple[str, ...]]:
    """Return the main-slot text of an asset page, or a validation error.

    Only a live, non-suppressed, non-redirect namespace-8 page qualifies. The
    lookup keys on namespace ID and normalized title, so a page stored under the
    legacy ``MediaWiki:`` alias supplies the same asset.
    """
    try:
        normalized = normalize_title(full_title, namespace=MEDIAWIKI)
    except InvalidTitle as exc:
        return "", (str(exc),)
    binding = (
        TitleBinding.objects.select_related("page", "page__current_revision")
        .filter(
            namespace=normalized.namespace,
            normalized_title=normalized.key,
            released_at__isnull=True,
        )
        .first()
    )
    if binding is None:
        return "", (f"{full_title} does not exist",)
    page = binding.page
    if page.is_deleted:
        return "", (f"{full_title} is deleted",)
    if page.is_suppressed:
        return "", (f"{full_title} is suppressed",)
    if page.redirect_target_id is not None:
        return "", (f"{full_title} is a redirect",)
    revision = page.current_revision
    if revision is None:
        return "", (f"{full_title} has no current revision",)
    if revision.suppressed:
        return "", (f"{full_title} has a suppressed current revision",)
    try:
        return get_revision_state(revision)[SlotRole.MAIN].text, ()
    except RevisionStateError:
        return "", (f"{full_title} has no main slot",)


def validate_gadget_definition(definition: GadgetDefinition) -> GadgetDefinition:
    """Resolve referenced assets and attach validation errors and payload text.

    A definition that already failed parsing keeps its parse errors; assets are
    still resolved so an editor sees every problem at once.
    """
    errors = list(definition.errors)
    script_parts: list[str] = []
    style_parts: list[str] = []

    for raw in definition.scripts:
        full_title, title_errors = _normalized_asset_title(raw)
        errors.extend(title_errors)
        if title_errors:
            continue
        text, asset_errors = _asset_text(full_title)
        errors.extend(f"script {raw}: {error}" for error in asset_errors)
        if not asset_errors:
            script_parts.append(text)

    for raw in definition.styles:
        full_title, title_errors = _normalized_asset_title(raw)
        errors.extend(title_errors)
        if title_errors:
            continue
        text, asset_errors = _asset_text(full_title)
        errors.extend(f"style {raw}: {error}" for error in asset_errors)
        if not asset_errors:
            style_parts.append(text)

    return replace(
        definition,
        script_text="\n".join(script_parts),
        style_text="\n".join(style_parts),
        errors=tuple(dict.fromkeys(errors)),
    )


def _is_definition_title(title: str) -> bool:
    """Return whether ``title`` names a gadget definition rather than an asset."""
    return (
        title.startswith(GADGET_PREFIX)
        and len(title) > len(GADGET_PREFIX)
        and not title.casefold().endswith(GADGET_ASSET_SUFFIXES)
    )


def _discover_definitions() -> tuple[GadgetDefinition, ...]:
    """Read every live namespace-8 definition page and parse it.

    The title prefix lives in the title-binding projection, not on ``Page``, so
    the query joins the active primary binding to narrow the rows and still
    filters asset suffixes in Python. The result is capped after filtering so a
    large interface-message catalogue cannot hide a definition behind the limit.
    """
    pages = (
        Page.objects.filter(
            namespace=MEDIAWIKI,
            is_deleted=False,
            is_suppressed=False,
            redirect_target__isnull=True,
            current_revision__suppressed=False,
            title_bindings__is_primary=True,
            title_bindings__released_at__isnull=True,
            title_bindings__display_title__startswith=GADGET_PREFIX,
        )
        .exclude(current_revision__isnull=True)
        .select_related("current_revision")
        .prefetch_related(active_primary_bindings_prefetch())
        .distinct()
        .order_by("pk")
    )
    definitions: list[GadgetDefinition] = []
    for page in pages:
        if len(definitions) >= MAX_GADGETS:
            break
        title = page.primary_title
        if not title or not _is_definition_title(title):
            continue
        revision = page.current_revision
        if revision is None:
            definitions.append(_empty_definition(title, ["The page has no current revision"]))
            continue
        try:
            text = get_revision_state(revision)[SlotRole.MAIN].text
        except RevisionStateError:
            definitions.append(_empty_definition(title, ["The page has no main slot"]))
            continue
        definitions.append(validate_gadget_definition(parse_gadget_definition(title, text)))
    return tuple(sorted(definitions, key=lambda item: item.name.casefold()))


def _cache_version() -> int:
    """Return the current gadget cache generation, creating it on first use."""
    try:
        return int(cache.get(GADGET_CACHE_VERSION_KEY, 0))
    except (TypeError, ValueError):
        return 0


def invalidate_gadget_cache() -> None:
    """Start a new cache generation so every worker re-reads definitions.

    Called by the interface projection after any namespace-8 revision, so an
    edit to a definition or to one of its assets is visible immediately in the
    process that wrote it.
    """
    try:
        cache.incr(GADGET_CACHE_VERSION_KEY)
    except ValueError:
        cache.set(GADGET_CACHE_VERSION_KEY, time.time_ns(), None)
    except Exception:  # pragma: no cover - a cache failure must not break writes
        logger.exception("Could not invalidate the gadget cache")


def clear_gadget_cache() -> None:
    """Jump to a unique generation. Intended for tests and maintenance."""
    try:
        cache.set(GADGET_CACHE_VERSION_KEY, time.time_ns(), None)
    except Exception:  # pragma: no cover - defensive
        logger.exception("Could not clear the gadget cache")


def gadget_definitions() -> tuple[GadgetDefinition, ...]:
    """Return every parsed definition, valid or invalid, from the shared cache.

    The cached tuple contains only plain dataclasses and strings, so it is safe
    for locmem, Redis and memcached backends alike.
    """
    cache_key = f"djanki.gadgets.{_cache_version()}"
    cached = cache.get(cache_key)
    if isinstance(cached, tuple):
        return cached
    try:
        definitions = _discover_definitions()
    except DatabaseError:
        # Before the page tables exist (health checks, early migrations) there
        # is nothing to load; rendering must still work.
        logger.debug("Gadget tables are not available yet", exc_info=True)
        return ()
    cache.set(cache_key, definitions, GADGET_CACHE_TTL_SECONDS)
    return definitions


def available_gadgets() -> tuple[GadgetDefinition, ...]:
    """Return only definitions that parsed cleanly and whose assets exist."""
    return tuple(definition for definition in gadget_definitions() if definition.valid)


def gadget_choices() -> list[dict[str, object]]:
    """Return the selectable gadgets as plain mappings for forms and templates."""
    return [
        {
            "name": definition.name,
            "title": definition.title,
            "description": definition.description,
            "default": definition.default,
            "targets": list(definition.targets),
        }
        for definition in available_gadgets()
    ]


def _stored_selection(user) -> list[str] | None:
    """Return the user's explicit gadget names, or ``None`` for "use defaults".

    Anonymous readers have no preference row, and an existing row whose
    ``gadgets`` column is ``None`` has never saved the section.
    """
    if not getattr(user, "is_authenticated", False):
        return None
    from apps.user.models import UserPreferences

    try:
        row = UserPreferences.objects.filter(user=user).only("gadgets").first()
    except DatabaseError:
        return None
    if row is None or row.gadgets is None:
        return None
    return [str(name) for name in row.gadgets if isinstance(name, str)]


def selected_gadget_names(user) -> set[str]:
    """Return the gadget page names enabled for ``user`` by preference.

    Defaults apply when the user has no explicit selection. An explicit but
    empty selection enables nothing, which is how a reader turns every gadget
    off.
    """
    gadgets = available_gadgets()
    available = {definition.name for definition in gadgets}
    stored = _stored_selection(user)
    if stored is None:
        return {definition.name for definition in gadgets if definition.default}
    return {name for name in stored if name in available}


def request_targets(request) -> set[str]:
    """Return the gadget target set for a request.

    There is no separate mobile site yet, so a mobile user agent selects the
    ``mobile`` bucket and everything else selects ``desktop``.
    """
    agent = (request.META.get("HTTP_USER_AGENT") or "").casefold()
    if any(token in agent for token in ("mobile", "android", "iphone", "ipad")):
        return {"mobile"}
    return {"desktop"}


def enabled_gadgets(
    user,
    *,
    targets: Iterable[str] | None = None,
) -> tuple[GadgetDefinition, ...]:
    """Return the valid gadgets active for ``user`` and the current target set."""
    active_targets = set(GADGET_TARGETS) if targets is None else set(targets)
    selected = selected_gadget_names(user)
    return tuple(
        definition
        for definition in available_gadgets()
        if definition.name in selected and set(definition.targets) & active_targets
    )


def gadget_payloads(
    user,
    *,
    targets: Iterable[str] | None = None,
) -> tuple[str, str]:
    """Return the concatenated ``(css, js)`` payloads for the enabled gadgets.

    Definitions are ordered by page title, and each gadget's styles and scripts
    keep the order given in its JSON. The base template injects the results
    after ``Common.css`` and ``Common.js``.
    """
    definitions = enabled_gadgets(user, targets=targets)
    css = "\n".join(item.style_text for item in definitions if item.style_text.strip())
    js = "\n".join(item.script_text for item in definitions if item.script_text.strip())
    return css, js


def validate_gadget_selection(names: Iterable[object]) -> list[str]:
    """Return only the submitted names that still name an available gadget.

    Preferences are stored by page title. Removed, renamed or newly invalid
    gadgets are dropped rather than kept as stale selections.
    """
    available = {definition.name for definition in available_gadgets()}
    result: list[str] = []
    for name in names:
        value = str(name)
        if value in available and value not in result:
            result.append(value)
    return result


__all__ = [
    "DEFAULT_TARGETS",
    "GADGET_ASSET_SUFFIXES",
    "GADGET_CACHE_TTL_SECONDS",
    "GADGET_CACHE_VERSION_KEY",
    "GADGET_PREFIX",
    "GADGET_TARGETS",
    "GadgetDefinition",
    "available_gadgets",
    "clear_gadget_cache",
    "enabled_gadgets",
    "gadget_choices",
    "gadget_definitions",
    "gadget_payloads",
    "invalidate_gadget_cache",
    "parse_gadget_definition",
    "request_targets",
    "selected_gadget_names",
    "validate_gadget_definition",
    "validate_gadget_selection",
]
