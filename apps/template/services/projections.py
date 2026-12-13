"""Template transclusion projections and cascade protection lookup."""

from __future__ import annotations

import logging

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.constants import CODE_CONTENT_MODELS, ContentModel, ProtectionLevel, SlotRole
from apps.core.exceptions import InvalidTitle, PageNotFound, RedirectLoop
from apps.core.models.page import Page
from apps.core.models.protection import PageProtection
from apps.core.models.revision import Revision
from apps.core.namespaces import MODULE, TEMPLATE
from apps.core.services.parser import parse_markdown_facts, parse_wikitext
from apps.core.services.revisions import get_revision_state
from apps.core.services.titles import resolve_title
from apps.template.models import TemplateBinding
from apps.template.services.templatedata import strip_templatedata
from apps.template.services.transclusion import (
    expand_templates_with_tracking,
    module_targets,
)

logger = logging.getLogger(__name__)


def enrich_tracking_categories(
    *,
    page,
    author,
    properties: dict,
    main_text: str,
) -> dict:
    """Return properties with server-managed tracking categories recomputed.

    Runs before the revision is created, so a page that stops erroring loses its
    tracking key on its next revision. Module pages hold Lua source and are skipped.
    Expansion failures and budget aborts degrade to the existing properties rather
    than failing an edit; the render path still fails closed independently.
    """
    from apps.core.namespaces import MODULE, namespace_name
    from apps.core.services.content import copy_properties

    if page is None or page.namespace == MODULE:
        return properties
    titles = properties.get("titles")
    primary = titles.get("primary") if isinstance(titles, dict) else ""
    if not isinstance(primary, str) or not primary.strip():
        return properties
    prefix = namespace_name(page.namespace)
    context_title = f"{prefix}:{primary}" if prefix else primary
    try:
        result = expand_templates_with_tracking(
            strip_templatedata(main_text),
            user=author,
            context_title=context_title,
        )
    except Exception:  # noqa: BLE001 - expansion must never block a page write
        logger.exception("Tracking category expansion failed")
        return properties
    updated = copy_properties(properties)
    if result.tracking_categories:
        updated["tracking_categories"] = list(result.tracking_categories)
    else:
        updated.pop("tracking_categories", None)
    return updated


def _resolved_templates(revision: Revision) -> dict[int, tuple[str, str]]:
    """Resolve distinct template and module targets in a revision to their pages."""
    main = get_revision_state(revision)[SlotRole.MAIN]
    if main.content_model in CODE_CONTENT_MODELS:
        # CSS, JavaScript and JSON are data; never parse them as wikitext.
        return {}
    text = strip_templatedata(main.text)
    if main.content_model == ContentModel.MARKDOWN:
        targets = parse_markdown_facts(text).template_targets
    else:
        targets = parse_wikitext(text).template_targets
    desired: dict[int, tuple[str, str]] = {}
    for raw_title in targets:
        try:
            resolution = resolve_title(raw_title, TEMPLATE)
        except (InvalidTitle, PageNotFound, RedirectLoop):
            continue
        desired[resolution.page.pk] = (
            resolution.requested.key,
            resolution.canonical_binding.display_title,
        )
    for module_name in module_targets(text):
        try:
            resolution = resolve_title(module_name, MODULE)
        except (InvalidTitle, PageNotFound, RedirectLoop):
            continue
        desired[resolution.page.pk] = (
            resolution.requested.key,
            resolution.canonical_binding.display_title,
        )
    return desired


def sync_template_bindings(
    *,
    page: Page,
    revision: Revision,
    properties: dict[str, object],
) -> None:
    """Reconcile a page's current template references inside its revision transaction."""
    desired = _resolved_templates(revision)

    current = TemplateBinding.objects.select_for_update().filter(source_page=page)
    stale_ids = current.exclude(template_page_id__in=desired).values_list("pk", flat=True)
    TemplateBinding.objects.filter(pk__in=stale_ids).delete()
    for template_page_id, (normalized_title, display_title) in desired.items():
        TemplateBinding.objects.update_or_create(
            source_page=page,
            template_page_id=template_page_id,
            defaults={
                "source_revision": revision,
                "normalized_title": normalized_title,
                "display_title": display_title,
                "updated_at": timezone.now(),
            },
        )


def release_template_bindings(*, page: Page, revision: Revision) -> None:
    """Remove a deleted page's template bindings; restore resynchronizes them."""
    TemplateBinding.objects.filter(source_page=page).delete()


def cascading_protection_levels(*, page: Page, action: str) -> tuple[str, ...]:
    """Find active cascading protection levels inherited through template nesting."""
    if not page.pk:
        return ()

    visited = {page.pk}
    frontier = {page.pk}
    levels: set[str] = set()
    now = timezone.now()
    for _ in range(10):
        parent_ids = set(
            TemplateBinding.objects.filter(
                template_page_id__in=frontier,
                source_page__is_deleted=False,
                source_page__is_suppressed=False,
                source_page__current_revision__suppressed=False,
            )
            .exclude(source_page_id__in=visited)
            .values_list("source_page_id", flat=True)
        )
        if not parent_ids:
            break
        levels.update(
            PageProtection.objects.filter(
                page_id__in=parent_ids,
                action=action,
                cascade=True,
            )
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .exclude(level=ProtectionLevel.OPEN)
            .values_list("level", flat=True)
        )
        visited.update(parent_ids)
        frontier = parent_ids
    return tuple(levels)


def rebuild_template_bindings(*, check_only: bool = False) -> int:
    """Rebuild current template references from live page revisions.

    In check mode, returns the number of expected/actual binding pairs that differ
    and makes no changes. Otherwise, returns the prior row count after replacing all
    bindings atomically.
    """
    from apps.core.models.page import Page

    pages = (
        Page.objects.exclude(current_revision__isnull=True)
        .select_related("current_revision")
        .order_by("pk")
    )
    old_count = TemplateBinding.objects.count()
    if check_only:
        expected: set[tuple[int, int, int, str, str]] = set()
        for page in pages.iterator():
            revision = page.current_revision
            if revision is None:
                continue
            expected.update(
                (
                    page.pk,
                    template_page_id,
                    revision.pk,
                    normalized_title,
                    display_title,
                )
                for template_page_id, (normalized_title, display_title) in _resolved_templates(
                    revision
                ).items()
            )
        actual = set(
            TemplateBinding.objects.values_list(
                "source_page_id",
                "template_page_id",
                "source_revision_id",
                "normalized_title",
                "display_title",
            )
        )
        return len(expected.symmetric_difference(actual))

    with transaction.atomic():
        TemplateBinding.objects.all().delete()
        for page in pages.iterator():
            revision = page.current_revision
            if revision is None:
                continue
            sync_template_bindings(page=page, revision=revision, properties={})
    return old_count
