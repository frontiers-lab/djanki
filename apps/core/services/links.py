"""Link and external-link projection synchronization and rebuilds.

The projections are derived from the parse facts of the revision's main slot, so
read-only pages (wanted pages, lonely pages, what-links-here) never scan page text
at request time. Rows are never deleted; ``released_at IS NULL`` means active.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Q
from django.utils import timezone

from apps.core.constants import ContentModel, SlotRole
from apps.core.exceptions import InvalidTitle
from apps.core.models.link_binding import ExternalLinkBinding, LinkBinding
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import CATEGORY, FILE, MAIN, TEMPLATE, namespace_name
from apps.core.services.parser import (
    ParsedMarkdown,
    ParsedWikitext,
    parse_markdown_facts,
    parse_wikitext,
)
from apps.core.services.revisions import get_revision_state
from apps.core.services.rebuild import rebuild_page
from apps.core.titles import NormalizedTitle, normalize_title, render_title_key

MAX_EXTERNAL_URL_CHARS = 2048
"""Character budget for an external URL (matches the column)."""

MAX_EXTERNAL_URL_BYTES = 2048
"""UTF-8 byte budget, kept below PostgreSQL's btree entry limit."""


@dataclass
class LinkRebuildReport:
    """Counts produced by one link-projection rebuild."""

    pages_scanned: int = 0
    released: int = 0
    created: int = 0
    drift: int = 0


def _canonical_target(raw: str, *, default_namespace: int) -> NormalizedTitle | None:
    """Return the normalized reference target, or ``None`` for unusable targets."""
    value = raw.strip()
    leading_colon = value.startswith(":")
    if leading_colon:
        value = value[1:].strip()
    value = value.split("#", 1)[0].strip()
    if not value:
        return None

    prefix, separator, remainder = value.partition(":")
    if separator and prefix.strip().replace("_", " ").casefold() == "image":
        value = f"{namespace_name(FILE)}:{remainder}"

    try:
        return normalize_title(value, MAIN if leading_colon else default_namespace)
    except InvalidTitle:
        return None


def existing_render_titles(text: str) -> set[str]:
    """Return renderer title keys for internal links whose page already exists.

    The renderer itself never queries the database. Callers pass this set as
    ``existing_titles`` so links to missing pages get ``class="new"``. Each source
    link target is resolved with the site namespace registry and one bulk active
    ``TitleBinding`` query; category and file targets are skipped because the
    renderer hides or reformats them.
    """
    pending: list[tuple[str, int, str]] = []
    seen: set[tuple[int, str]] = set()
    for raw in parse_wikitext(text).link_targets:
        normalized = _canonical_target(raw, default_namespace=MAIN)
        if normalized is None or normalized.namespace in {CATEGORY, FILE}:
            continue
        key = (normalized.namespace, normalized.key)
        if key in seen:
            continue
        seen.add(key)
        pending.append((render_title_key(raw), normalized.namespace, normalized.key))
    if not pending:
        return set()
    query = Q()
    for _render_key, namespace, normalized_key in pending:
        query |= Q(namespace=namespace, normalized_title=normalized_key)
    existing = set(
        TitleBinding.objects.filter(
            query,
            released_at__isnull=True,
            page__is_deleted=False,
        ).values_list("namespace", "normalized_title")
    )
    return {
        render_key
        for render_key, namespace, normalized_key in pending
        if (namespace, normalized_key) in existing
    }


def _desired_references(revision: Revision) -> tuple[dict[tuple[str, int, str], str], set[str]]:
    """Return desired ``(kind, namespace, key) -> display`` rows and external URLs."""
    main = get_revision_state(revision)[SlotRole.MAIN]
    facts: ParsedMarkdown | ParsedWikitext
    if main.content_model == ContentModel.MARKDOWN:
        facts = parse_markdown_facts(main.text)
    elif main.content_model == ContentModel.WIKITEXT:
        facts = parse_wikitext(main.text)
    else:
        return {}, set()
    links = facts.link_targets
    templates = facts.template_targets
    external = facts.external_links

    desired: dict[tuple[str, int, str], str] = {}
    for kind, targets, default_namespace in (
        (LinkBinding.KIND_LINK, links, 0),
        (LinkBinding.KIND_TRANSCLUSION, templates, TEMPLATE),
    ):
        for raw in targets:
            normalized = _canonical_target(raw, default_namespace=default_namespace)
            if normalized is None:
                continue
            desired.setdefault(
                (kind, normalized.namespace, normalized.key),
                normalized.display,
            )
    return desired, {url for url in external if _fits_external_url(url)}


def _fits_external_url(url: str) -> bool:
    """Return whether a URL fits the storage column and index budget."""
    if not url:
        return False
    if len(url) > MAX_EXTERNAL_URL_CHARS:
        return False
    return len(url.encode("utf-8")) <= MAX_EXTERNAL_URL_BYTES


def sync_link_bindings(*, page: Page, revision: Revision, properties: dict) -> None:
    """Reconcile a page's link and external-link bindings with its revision.

    Runs inside the caller's revision transaction. Removed references are released,
    never deleted; new references record ``created_revision``. ``properties`` is
    accepted for the projection-registry contract but is not used.
    """
    desired, desired_urls = _desired_references(revision)
    now = timezone.now()

    active = list(
        LinkBinding.objects.select_for_update()
        .filter(source_page=page, released_at__isnull=True)
        .order_by("id")
    )
    active_by_key = {
        (binding.kind, binding.namespace, binding.normalized_title): binding for binding in active
    }
    for binding in active:
        key = (binding.kind, binding.namespace, binding.normalized_title)
        if desired.get(key) != binding.display_title:
            binding.released_at = now
            binding.released_revision = revision
            binding.save(update_fields=["released_at", "released_revision"])

    for key, display_title in desired.items():
        existing = active_by_key.get(key)
        if existing is not None and existing.released_at is None:
            continue
        kind, namespace, normalized_title = key
        LinkBinding.objects.create(
            source_page=page,
            kind=kind,
            namespace=namespace,
            display_title=display_title,
            normalized_title=normalized_title,
            created_revision=revision,
        )

    active_external = list(
        ExternalLinkBinding.objects.select_for_update()
        .filter(source_page=page, released_at__isnull=True)
        .order_by("id")
    )
    for external_binding in active_external:
        if external_binding.url not in desired_urls:
            external_binding.released_at = now
            external_binding.released_revision = revision
            external_binding.save(update_fields=["released_at", "released_revision"])

    active_urls = {
        external_binding.url
        for external_binding in active_external
        if external_binding.released_at is None
    }
    for url in desired_urls:
        if url in active_urls:
            continue
        ExternalLinkBinding.objects.create(
            source_page=page,
            url=url,
            created_revision=revision,
        )


def rebuild_link_bindings(*, check_only: bool = False) -> LinkRebuildReport:
    """Reconcile link bindings with every page's current revision."""
    report = LinkRebuildReport()
    pages = Page.objects.order_by("pk")
    snapshots = pages.select_related("current_revision") if check_only else pages.only("pk")
    for snapshot in snapshots.iterator():
        with rebuild_page(snapshot, check_only=check_only) as page:
            if page is None:
                continue
            report.pages_scanned += 1
            if page.is_deleted:
                active_links = LinkBinding.objects.filter(
                    source_page=page, released_at__isnull=True
                )
                active_external = ExternalLinkBinding.objects.filter(
                    source_page=page, released_at__isnull=True
                )
                active_count = active_links.count() + active_external.count()
                if check_only:
                    report.drift += active_count
                    continue
                report.released += active_count
                now = timezone.now()
                active_links.update(released_at=now, released_revision_id=page.current_revision_id)
                active_external.update(
                    released_at=now, released_revision_id=page.current_revision_id
                )
                continue
            revision = page.current_revision
            if revision is None:
                continue
            desired, desired_urls = _desired_references(revision)

            active = list(LinkBinding.objects.filter(source_page=page, released_at__isnull=True))
            actual = {
                (binding.kind, binding.namespace, binding.normalized_title): binding.display_title
                for binding in active
            }
            actual_urls = set(
                ExternalLinkBinding.objects.filter(
                    source_page=page, released_at__isnull=True
                ).values_list("url", flat=True)
            )

            if check_only:
                report.drift += len(set(desired.items()) ^ set(actual.items()))
                report.drift += len(desired_urls ^ actual_urls)
                continue

            report.released += len(set(actual.items()) - set(desired.items()))
            report.released += len(actual_urls - desired_urls)
            report.created += len(set(desired.items()) - set(actual.items()))
            report.created += len(desired_urls - actual_urls)
            sync_link_bindings(page=page, revision=revision, properties={})

    return report
