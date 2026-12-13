"""Category binding synchronization and rebuilds."""

from __future__ import annotations

from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.exceptions import InvalidTitle, RevisionStateError
from apps.core.namespaces import CATEGORY
from apps.core.titles import normalize_title
from apps.property.models.category import CategoryBinding


@dataclass(frozen=True)
class _CategorySpec:
    """One normalized category membership with its effective sort key."""

    key: str
    display: str
    sort_key: str
    is_tracking: bool = False


def _category_entries(properties: dict) -> list[tuple[str, str]]:
    """Return ``(raw_title, explicit_sort_key)`` pairs from ``properties.categories``.

    Entries may be plain strings or objects with ``title`` and an optional
    ``sort_key``. The object form is what the browser property editor writes when a
    member needs an explicit sort key.
    """
    raw_categories = properties.get("categories", [])
    if not isinstance(raw_categories, list):
        raise InvalidTitle("properties.categories must be a list")
    entries: list[tuple[str, str]] = []
    for raw in raw_categories:
        if isinstance(raw, str):
            if not raw.strip():
                raise InvalidTitle("Category titles must be non-empty strings")
            entries.append((raw, ""))
            continue
        if not isinstance(raw, dict):
            raise InvalidTitle("Category entries must be strings or objects")
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            raise InvalidTitle("Category entries require a non-empty title")
        sort_key = raw.get("sort_key", "")
        if not isinstance(sort_key, str):
            raise InvalidTitle("Category sort keys must be strings")
        entries.append((title, sort_key))
    return entries


def _default_sort_key(properties: dict) -> str:
    """Return the page's default sort key, or an empty string."""
    value = properties.get("default_sort_key", "")
    return value if isinstance(value, str) else ""


def _primary_title(properties: dict) -> str:
    """Return the page's primary title for use as the last-resort sort key."""
    titles = properties.get("titles")
    if isinstance(titles, dict):
        primary = titles.get("primary")
        if isinstance(primary, str):
            return primary.strip()
    return ""


def _entry_title(entry: object) -> str | None:
    """Return the title of a string or object category entry."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        title = entry.get("title")
        if isinstance(title, str):
            return title
    return None


def _entry_with_title(entry: object, title: str) -> object:
    """Return a category entry with its title replaced, preserving its shape."""
    if isinstance(entry, dict):
        updated = dict(entry)
        updated["title"] = title
        return updated
    return title


def _tracking_titles(properties: dict) -> list[str]:
    """Return the server-managed tracking category titles from properties.

    The key is written by the template expansion service, never by editors; a
    malformed or non-list value is ignored rather than failing the revision.
    """
    raw = properties.get("tracking_categories", [])
    if not isinstance(raw, list):
        return []
    return [title for title in raw if isinstance(title, str) and title.strip()]


def _desired_categories(properties: dict) -> dict[str, _CategorySpec]:
    """Return a normalized ``key -> spec`` map from properties.

    The effective sort key is the explicit key, else ``default_sort_key``, else the
    member page's primary title, matching MediaWiki's implicit sort key. Tracking
    categories are merged last so a server-managed membership wins over an editor
    listing the same title, and are marked ``is_tracking`` for reader-facing hiding.
    """
    default_sort_key = _default_sort_key(properties)
    primary_title = _primary_title(properties)
    desired: dict[str, _CategorySpec] = {}
    for raw, sort_key in _category_entries(properties):
        normalized = normalize_title(raw, CATEGORY)
        if normalized.namespace != CATEGORY:
            raise InvalidTitle("Categories must use the Category namespace")
        desired[normalized.key] = _CategorySpec(
            key=normalized.key,
            display=normalized.display,
            sort_key=sort_key or default_sort_key or primary_title,
        )
    for raw in _tracking_titles(properties):
        normalized = normalize_title(raw, CATEGORY)
        if normalized.namespace != CATEGORY:
            raise InvalidTitle("Tracking categories must use the Category namespace")
        desired[normalized.key] = _CategorySpec(
            key=normalized.key,
            display=normalized.display,
            sort_key=default_sort_key or primary_title,
            is_tracking=True,
        )
    return desired


def sync_category_bindings(*, page, revision, properties: dict) -> None:
    """Reconcile category bindings with a properties object.

    Runs inside the caller's transaction. Removed memberships are released, never
    deleted; new memberships use ``created_revision=revision``. Multiple pages may
    belong to the same category, so there is no cross-page conflict.
    """
    desired = _desired_categories(properties)
    active = list(
        CategoryBinding.objects.select_for_update()
        .filter(page=page, released_at__isnull=True)
        .order_by("id")
    )
    active_by_key = {
        binding.normalized_title: binding for binding in active if binding.namespace == CATEGORY
    }

    now = timezone.now()
    for binding in active:
        wanted = desired.get(binding.normalized_title) if binding.namespace == CATEGORY else None
        if (
            wanted is None
            or wanted.display != binding.display_title
            or wanted.sort_key != binding.sort_key
            or wanted.is_tracking != binding.is_tracking
        ):
            binding.released_at = now
            binding.released_revision = revision
            binding.save(update_fields=["released_at", "released_revision"])

    for key, spec in desired.items():
        existing = active_by_key.get(key)
        if existing is not None and existing.released_at is None:
            continue
        try:
            with transaction.atomic():
                CategoryBinding.objects.create(
                    page=page,
                    namespace=CATEGORY,
                    display_title=spec.display,
                    normalized_title=key,
                    sort_key=spec.sort_key,
                    is_tracking=spec.is_tracking,
                    created_revision=revision,
                )
        except IntegrityError as exc:
            raise InvalidTitle("This page already has an active binding for that category") from exc


def rename_category_members(*, title_map: dict[str, str], author) -> None:
    """Update member properties when one or more category pages change title.

    The caller owns an atomic transaction. Each affected member receives a normal
    revision, so properties and the rebuildable category-binding projection stay in
    agreement. A title map allows category title swaps to be applied simultaneously.
    """
    from apps.core.models.page import Page
    from apps.core.services.pages import edit_page
    from apps.core.services.revisions import get_revision_state

    normalized_targets = {
        normalize_title(old_title, CATEGORY).key: normalize_title(new_title, CATEGORY)
        for old_title, new_title in title_map.items()
    }
    if not normalized_targets:
        return

    member_ids = (
        CategoryBinding.objects.filter(
            namespace=CATEGORY,
            normalized_title__in=normalized_targets,
            released_at__isnull=True,
        )
        .values_list("page_id", flat=True)
        .distinct()
    )
    pages = (
        Page.objects.filter(pk__in=member_ids, is_deleted=False)
        .select_related("current_revision")
        .order_by("pk")
    )
    for page in pages:
        revision = page.current_revision
        if revision is None:
            raise RevisionStateError(
                "A page with an active category binding has no current revision"
            )
        state = get_revision_state(revision)
        properties = state["properties"].as_json()
        categories = properties.get("categories", [])
        if not isinstance(categories, list):
            categories = []
        unmapped_keys: set[str] = set()
        for entry in categories:
            raw_title = _entry_title(entry)
            if raw_title is None:
                continue
            category_key = normalize_title(raw_title, CATEGORY).key
            if category_key not in normalized_targets:
                unmapped_keys.add(category_key)
        inserted_target_keys: set[str] = set()
        updated_categories: list[object] = []
        changed = False
        for entry in categories:
            raw_title = _entry_title(entry)
            if raw_title is None:
                updated_categories.append(entry)
                continue
            normalized = normalize_title(raw_title, CATEGORY)
            target = normalized_targets.get(normalized.key)
            title = target.full_title if target is not None else raw_title
            changed = changed or title != raw_title
            if target is not None:
                target_key = target.key
                if target_key in unmapped_keys or target_key in inserted_target_keys:
                    changed = True
                    continue
                inserted_target_keys.add(target_key)
            updated_categories.append(_entry_with_title(entry, title))
        if changed:
            properties["categories"] = updated_categories
            edit_page(
                page_id=page.pk,
                author=author,
                base_revid=revision.pk,
                properties=properties,
                comment="Update category title after category move",
            )


@dataclass
class CategoryRebuildReport:
    """Counts produced by a category binding rebuild."""

    pages_scanned: int = 0
    released: int = 0
    created: int = 0


def rebuild_category_bindings(*, check_only: bool = False) -> CategoryRebuildReport:
    """Rebuild category bindings from every live page's current revision."""
    from apps.core.models.page import Page
    from apps.core.services.revisions import get_revision_state

    report = CategoryRebuildReport()
    pages = (
        Page.objects.filter(is_deleted=False)
        .exclude(current_revision__isnull=True)
        .select_related("current_revision")
    )
    for page in pages.iterator():
        report.pages_scanned += 1
        revision = page.current_revision
        if revision is None:
            continue
        state = get_revision_state(revision)
        properties = state["properties"].as_json()
        desired = _desired_categories(properties)

        active = list(page.category_bindings.filter(released_at__isnull=True))
        active_keys = {
            binding.normalized_title for binding in active if binding.namespace == CATEGORY
        }
        to_release = {
            binding.normalized_title
            for binding in active
            if binding.namespace != CATEGORY
            or binding.normalized_title not in desired
            or desired[binding.normalized_title].display != binding.display_title
            or desired[binding.normalized_title].sort_key != binding.sort_key
            or desired[binding.normalized_title].is_tracking != binding.is_tracking
        }
        to_create = {key for key in desired if key not in active_keys or key in to_release}

        report.released += len(to_release)
        report.created += len(to_create)
        if not check_only:
            with transaction.atomic():
                sync_category_bindings(
                    page=page,
                    revision=revision,
                    properties=properties,
                )

    return report
