"""Change tag registry and revision tag application (ADR 0026).

Tags are revision-scoped metadata: defining a tag is a site-management act, while
applying one is an edit-time act. Both write paths run inside the caller's
transaction, so an unknown, inactive or unauthorised tag aborts the whole edit.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from django.db import transaction
from django.utils import timezone

from common.utils import actor_name
from apps.core.exceptions import ContentValidationError, InactiveTag, UnknownTag
from apps.core.models.revision import Revision
from apps.core.models.tag import ChangeTag, RevisionTag
from apps.core.permissions import require
from apps.core.services.hooks_helpers import emit_tags_applied, emit_tags_removed

TAG_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
"""MediaWiki-compatible tag slug: 1-64 ASCII letters, digits, dot, underscore, hyphen."""

BUILTIN_CHANGE_TAGS: dict[str, str] = {
    "rollback": "Reverted edits using rollback",
    "mw-undo": "Edits reverted using the undo feature",
    "mw-manual-revert": "Edits manually reverted to an earlier revision",
    "mw-replace": "Edits that replaced the page text",
    "mw-blank": "Edits that blanked the page",
}
"""Tags a fresh wiki shares with MediaWiki's built-in tag vocabulary."""


def parse_tag_names(raw: str | Iterable[str] | None) -> list[str]:
    """Return unique, trimmed tag names from a pipe/comma string or an iterable.

    MediaWiki action parameters use pipes; REST and browser forms use commas. Both
    separators are accepted so one helper serves every boundary.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        parts: Iterable[str] = raw.replace("|", ",").split(",")
    else:
        parts = raw
    seen: set[str] = set()
    names: list[str] = []
    for part in parts:
        if not isinstance(part, str):
            raise ContentValidationError("Change tag names must be strings")
        name = part.strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def validate_tag_name(name: str) -> str:
    """Validate and return a tag slug.

    Raises:
        ContentValidationError: If the name is not 1-64 safe ASCII slug characters.
    """
    if not isinstance(name, str) or not TAG_NAME_PATTERN.match(name):
        raise ContentValidationError(
            "Change tag names must be 1-64 ASCII letters, digits, dots, underscores "
            "or hyphens, starting with a letter or digit"
        )
    return name


def resolve_tags(
    names: Sequence[str] | None,
    *,
    actor,
    for_apply: bool = True,
) -> list[ChangeTag]:
    """Resolve tag names to registry rows, preserving the requested order.

    ``for_apply=True`` additionally requires ``core.apply_change_tags`` and rejects
    inactive tags. Read paths (for example rendering a filter's known values) may
    pass ``for_apply=False`` to resolve inactive tags too.

    Raises:
        UnknownTag: If any name is not registered.
        InactiveTag: If applying a tag that has been deactivated.
        PermissionDenied: If ``for_apply`` and the actor may not apply tags.
    """
    requested = parse_tag_names(names)
    if not requested:
        return []
    if for_apply:
        require(actor, "apply_change_tags")

    found = {tag.name: tag for tag in ChangeTag.objects.filter(name__in=requested)}
    missing = [name for name in requested if name not in found]
    if missing:
        raise UnknownTag(details={"tags": missing})
    resolved = [found[name] for name in requested]
    if for_apply:
        inactive = [tag.name for tag in resolved if not tag.active]
        if inactive:
            raise InactiveTag(details={"tags": inactive})
    return resolved


def define_change_tag(
    *,
    name: str,
    actor,
    display_name: str = "",
    description: str = "",
) -> ChangeTag:
    """Create or update a tag definition.

    Existing tags keep their active state and original definition timestamp; a
    non-empty display name or description updates the presentation metadata.

    Raises:
        PermissionDenied: If the actor lacks ``core.manage_change_tags``.
        ContentValidationError: If the name is not a safe slug.
    """
    require(actor, "manage_change_tags")
    validate_tag_name(name)
    with transaction.atomic():
        tag, created = ChangeTag.objects.select_for_update().get_or_create(
            name=name,
            defaults={
                "display_name": display_name.strip(),
                "description": description.strip(),
                "defined_by": actor if getattr(actor, "pk", None) else None,
                "defined_by_name": actor_name(actor),
                "defined_at": timezone.now(),
            },
        )
        if not created:
            changed: list[str] = []
            if display_name.strip() and display_name.strip() != tag.display_name:
                tag.display_name = display_name.strip()
                changed.append("display_name")
            if description.strip() and description.strip() != tag.description:
                tag.description = description.strip()
                changed.append("description")
            if changed:
                tag.save(update_fields=changed)
        return tag


def set_change_tag_active(*, name: str, active: bool, actor) -> ChangeTag:
    """Activate or deactivate a tag without deleting its history.

    Raises:
        PermissionDenied: If the actor lacks ``core.manage_change_tags``.
        UnknownTag: If the tag does not exist.
    """
    require(actor, "manage_change_tags")
    with transaction.atomic():
        try:
            tag = ChangeTag.objects.select_for_update().get(name=name)
        except ChangeTag.DoesNotExist as exc:
            raise UnknownTag(details={"tags": [name]}) from exc
        if tag.active != bool(active):
            tag.active = bool(active)
            tag.save(update_fields=["active"])
        return tag


def validated_tag_names(names: Sequence[str] | None, *, actor) -> list[str]:
    """Resolve and permission-check tag names for an operation without a revision.

    Delete, restore, protection and upload record tags only on the operation log;
    this helper still rejects unknown, inactive or unauthorised tags so those
    operations fail atomically instead of recording an invalid tag list.
    """
    return [tag.name for tag in resolve_tags(names, actor=actor, for_apply=True)]


def apply_revision_tags(revision: Revision, names: Sequence[str] | None, actor) -> list[ChangeTag]:
    """Apply tag names to a revision, idempotently, inside the caller's transaction.

    Returns the resolved tags in requested order. Existing applications are left
    untouched but still returned, so callers can echo the revision's effective tags.
    ``tag.apply`` fires for each newly written application, after the rows exist.

    Raises:
        UnknownTag: If a name is not registered.
        InactiveTag: If a tag is inactive.
        PermissionDenied: If the actor may not apply tags.
    """
    tags = resolve_tags(names, actor=actor, for_apply=True)
    if not tags:
        return []
    applied_by_name = actor_name(actor)
    now = timezone.now()
    created_names: list[str] = []
    with transaction.atomic():
        for tag in tags:
            _, created = RevisionTag.objects.get_or_create(
                revision=revision,
                tag=tag,
                defaults={
                    "applied_by": actor if getattr(actor, "pk", None) else None,
                    "applied_by_name": applied_by_name,
                    "applied_at": now,
                },
            )
            if created:
                created_names.append(tag.name)
        if created_names:
            emit_tags_applied(
                revision_id=revision.pk,
                tags=created_names,
                actor=actor,
            )
    return tags


def remove_revision_tags(revision: Revision, names: Sequence[str] | None, actor) -> list[ChangeTag]:
    """Remove tag names from a revision.

    Inactive tags may be removed: deactivation stops new applications but must not
    trap stale rows on historical revisions. ``tag.remove`` fires with the names
    actually deleted, after the rows are gone.

    Raises:
        UnknownTag: If a name is not registered.
        PermissionDenied: If the actor may not change tags.
    """
    require(actor, "apply_change_tags")
    tags = resolve_tags(names, actor=actor, for_apply=False)
    if not tags:
        return []
    with transaction.atomic():
        present = set(
            RevisionTag.objects.filter(revision=revision, tag__in=tags).values_list(
                "tag__name", flat=True
            )
        )
        removed_names = [tag.name for tag in tags if tag.name in present]
        if removed_names:
            RevisionTag.objects.filter(revision=revision, tag__in=tags).delete()
            emit_tags_removed(
                revision_id=revision.pk,
                tags=removed_names,
                actor=actor,
            )
    return tags


def revision_tag_names(revision: Revision) -> list[str]:
    """Return the revision's tag names in application order.

    Callers that prefetch the tag relation serve this without extra queries.
    """
    return [revision_tag.tag.name for revision_tag in revision.revision_tags.all()]


def seed_builtin_change_tags() -> dict[str, int]:
    """Create the built-in tags when missing and report how many were added.

    Idempotent: existing definitions, including custom display names, are never
    overwritten. The data migration and ``manage.py seed_change_tags`` share it.
    """
    created = 0
    for name, description in BUILTIN_CHANGE_TAGS.items():
        _, was_created = ChangeTag.objects.get_or_create(
            name=name,
            defaults={"description": description, "display_name": name},
        )
        if was_created:
            created += 1
    return {"created": created, "total": len(BUILTIN_CHANGE_TAGS)}
