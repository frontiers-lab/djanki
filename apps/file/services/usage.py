"""File-usage projection synchronization and rebuilds.

The projection is derived from parse-v1's ``images`` facts in the revision's main
slot. It exists so `prop=fileusage` can answer "which pages use this file?" without
scanning page text at read time.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.services.rebuild import rebuild_page

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import InvalidTitle
from apps.core.namespaces import FILE
from apps.core.services.parser import parse_markdown_facts, parse_wikitext
from apps.core.services.revisions import get_revision_state
from apps.core.titles import normalize_title
from apps.file.models import FileUsageBinding
from apps.file.services.names import resolve_file_names


@dataclass
class FileUsageRebuildReport:
    """Counts from one rebuild pass."""

    pages_scanned: int = 0
    released: int = 0
    created: int = 0


def _desired_usage(revision) -> dict[str, str]:
    """Return a normalized ``key -> display_title`` map of files used by a revision."""
    main = get_revision_state(revision)[SlotRole.MAIN]
    if main.content_model == ContentModel.MARKDOWN:
        images = parse_markdown_facts(main.text).images
    else:
        images = parse_wikitext(main.text).images
    resolved = resolve_file_names(list(images))
    desired: dict[str, str] = {}
    for raw in images:
        try:
            normalized = normalize_title(raw, FILE)
        except InvalidTitle:
            continue
        if normalized.namespace != FILE:
            continue
        file_record = resolved.get(normalized.key)
        if file_record is None:
            desired[normalized.key] = normalized.display
            continue
        canonical = normalize_title(file_record.title, FILE)
        desired[canonical.key] = canonical.display
    return desired


def sync_file_usage_bindings(*, page, revision, properties: dict) -> None:
    """Reconcile file-usage bindings with the revision's parsed file links.

    Runs inside the caller's revision transaction. Removed uses are released, never
    deleted; new uses record ``created_revision``. ``properties`` is accepted for the
    projection-registry contract but is not used.
    """
    desired = _desired_usage(revision)
    active = list(
        FileUsageBinding.objects.select_for_update()
        .filter(page=page, released_at__isnull=True)
        .order_by("id")
    )
    active_by_key = {
        binding.normalized_title: binding for binding in active if binding.namespace == FILE
    }

    now = timezone.now()
    for binding in active:
        wanted = desired.get(binding.normalized_title) if binding.namespace == FILE else None
        if wanted is None or wanted != binding.display_title:
            binding.released_at = now
            binding.released_revision = revision
            binding.save(update_fields=["released_at", "released_revision"])

    for key, display_title in desired.items():
        existing = active_by_key.get(key)
        if existing is not None and existing.released_at is None:
            continue
        try:
            with transaction.atomic():
                FileUsageBinding.objects.create(
                    page=page,
                    namespace=FILE,
                    display_title=display_title,
                    normalized_title=key,
                    created_revision=revision,
                )
        except IntegrityError as exc:
            raise InvalidTitle("This page already has an active use of that file") from exc


def rebuild_file_usage_bindings(*, check_only: bool = False) -> FileUsageRebuildReport:
    """Reconcile file-usage bindings with every live page's current revision."""
    from apps.core.models.page import Page

    report = FileUsageRebuildReport()
    pages = (
        Page.objects.filter(is_deleted=False)
        .exclude(current_revision__isnull=True)
        .select_related("current_revision")
    )
    snapshots = pages if check_only else pages.only("pk").select_related(None)
    for snapshot in snapshots.iterator():
        with rebuild_page(snapshot, check_only=check_only) as page:
            if page is None or page.is_deleted:
                continue
            report.pages_scanned += 1
            revision = page.current_revision
            if revision is None:
                continue
            desired = _desired_usage(revision)
            active = list(page.file_usage_bindings.filter(released_at__isnull=True))
            active_keys = {
                binding.normalized_title for binding in active if binding.namespace == FILE
            }
            to_release = {
                binding.normalized_title
                for binding in active
                if binding.namespace != FILE
                or binding.normalized_title not in desired
                or desired[binding.normalized_title] != binding.display_title
            }
            to_create = {key for key in desired if key not in active_keys or key in to_release}
            report.released += len(to_release)
            report.created += len(to_create)
            if not check_only:
                sync_file_usage_bindings(page=page, revision=revision, properties={})
    return report


__all__ = [
    "FileUsageRebuildReport",
    "rebuild_file_usage_bindings",
    "sync_file_usage_bindings",
]
