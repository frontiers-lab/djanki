"""Registry of property-projection synchronizers.

Projection apps (``property`` today, later e.g. search) rebuild projections from the
``properties`` slot of every new revision. ``core`` must not import those apps — the
dependency would point the wrong way. Instead each projection app registers a
synchronizer at startup (``AppConfig.ready``) and ``core`` services call the registry
without knowing who is registered.

A synchronizer must accept keyword arguments ``page``, ``revision`` and ``properties``
and run inside the caller's transaction. Projection apps may also register a category
title-change handler so category moves can revise references without a core dependency
on the property app.
"""

from __future__ import annotations

from typing import Callable

ProjectionSync = Callable[..., None]
ProjectionRelease = Callable[..., None]
CategoryRenameHandler = Callable[..., None]
PageTitleHandler = Callable[..., None]
CascadeProtectionResolver = Callable[..., tuple[str, ...]]
PropertiesEnricher = Callable[..., dict]

_REGISTRATIONS: dict[str, ProjectionSync] = {}
_RELEASE_REGISTRATIONS: dict[str, ProjectionRelease] = {}
_CATEGORY_RENAME_HANDLERS: dict[str, CategoryRenameHandler] = {}
_PAGE_TITLE_HANDLERS: dict[str, PageTitleHandler] = {}
_CASCADE_PROTECTION_RESOLVERS: dict[str, CascadeProtectionResolver] = {}
_PROPERTIES_ENRICHERS: dict[str, PropertiesEnricher] = {}


def register_properties_enricher(name: str, enricher: PropertiesEnricher) -> None:
    """Register a server-managed properties decorator for new revisions.

    An enricher receives ``page``, ``author``, ``properties`` and ``main_text`` and
    returns the properties object to persist. It runs before the revision is
    created, so it can add derived keys (for example tracking categories) that
    clients are not allowed to forge. Registering the same name twice replaces the
    previous entry.
    """
    _PROPERTIES_ENRICHERS[name] = enricher


def enrich_properties(*, page, author, properties: dict, main_text: str) -> dict:
    """Run every registered enricher over the properties of a page being written.

    Callers are inside ``transaction.atomic()``. Enrichers must be deterministic for
    the supplied text and page and must not mutate ``properties`` in place.
    """
    for enricher in _PROPERTIES_ENRICHERS.values():
        properties = enricher(
            page=page,
            author=author,
            properties=properties,
            main_text=main_text,
        )
    return properties


def register_projection_sync(name: str, sync: ProjectionSync) -> None:
    """Register a projection synchronizer under a stable name.

    Registering the same name twice replaces the previous entry, so ``ready()`` may
    run more than once (e.g. under test overrides).
    """
    _REGISTRATIONS[name] = sync


def sync_projections(*, page, revision, properties: dict) -> None:
    """Run every registered synchronizer for a new revision.

    Callers are inside ``transaction.atomic()``; a failing synchronizer rolls the
    whole revision back, keeping projections consistent with page state.
    """
    from apps.core.services.parser import parse_cache

    with parse_cache():
        for sync in _REGISTRATIONS.values():
            sync(page=page, revision=revision, properties=properties)


def registered_projections() -> tuple[str, ...]:
    """Return the names of registered synchronizers (for diagnostics and tests)."""
    return tuple(_REGISTRATIONS)


def register_projection_release(name: str, release: ProjectionRelease) -> None:
    """Register a handler that releases a page's projection rows on delete."""
    _RELEASE_REGISTRATIONS[name] = release


def release_projections(*, page, revision) -> None:
    """Run every registered release handler inside the delete transaction."""
    for release in _RELEASE_REGISTRATIONS.values():
        release(page=page, revision=revision)


def register_category_rename_handler(name: str, handler: CategoryRenameHandler) -> None:
    """Register a handler that updates category references when category pages move."""
    _CATEGORY_RENAME_HANDLERS[name] = handler


def notify_category_titles_changed(*, title_map: dict[str, str], author) -> None:
    """Notify projection apps of category title changes inside the move transaction."""
    for handler in _CATEGORY_RENAME_HANDLERS.values():
        handler(title_map=title_map, author=author)


def register_page_title_handler(name: str, handler: PageTitleHandler) -> None:
    """Register a handler for a page primary-title change.

    Registering the same name twice replaces the previous entry, so ``ready()`` may
    run more than once (e.g. under test overrides).
    """
    _PAGE_TITLE_HANDLERS[name] = handler


def notify_page_title_changed(*, page, old_title: str, new_title: str) -> None:
    """Notify every registered handler after a page's primary title changes."""
    for handler in _PAGE_TITLE_HANDLERS.values():
        handler(page=page, old_title=old_title, new_title=new_title)


def register_cascade_protection_resolver(
    name: str,
    resolver: CascadeProtectionResolver,
) -> None:
    """Register a resolver for protection inherited through transclusion."""
    _CASCADE_PROTECTION_RESOLVERS[name] = resolver


def cascading_protection_levels(page, action: str) -> tuple[str, ...]:
    """Return all protection levels inherited by ``page`` for ``action``."""
    return tuple(
        level
        for resolver in _CASCADE_PROTECTION_RESOLVERS.values()
        for level in resolver(page=page, action=action)
    )
