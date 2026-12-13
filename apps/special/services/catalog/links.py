"""Link-graph report listings."""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, Exists, Min, OuterRef, Q
from django.utils import timezone

from apps.core.exceptions import InvalidTitle, PageNotFound, RedirectLoop
from apps.core.models.interwiki import InterwikiPrefix
from apps.core.models.link_binding import ExternalLinkBinding, LinkBinding
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import CATEGORY, FILE, TEMPLATE
from apps.core.permissions import can
from apps.core.selectors import active_primary_bindings_prefetch
from apps.core.services.titles import resolve_title
from apps.core.titles import normalize_title
from apps.file.models import File, FileUsageBinding
from apps.property.models.category import CategoryBinding
from apps.special.services.catalog.files import file_key
from apps.special.services.catalog.pages import lonely_page_queryset
from apps.special.services.cells import (
    datetime_cell,
    number_cell,
    page_cell,
    revision_cell,
    title_cell,
    url_cell,
)
from apps.special.services.listings import Column, Listing, Param
from apps.special.services.visibility import apply_visibility

TALK_NAMESPACES = (1, 3, 5, 7, 9, 11, 13, 15)
"""Built-in talk namespaces."""


def _active_title() -> Exists:
    """Return an ``Exists`` for an active title binding matching the outer row."""
    return Exists(
        TitleBinding.objects.filter(
            namespace=OuterRef("namespace"),
            normalized_title=OuterRef("normalized_title"),
            released_at__isnull=True,
        )
    )


def _wanted_links(user, kind: str, namespace: int):
    """Return unresolved references of one kind in one namespace, by count."""
    return (
        apply_visibility(
            user,
            LinkBinding.objects.filter(
                kind=kind,
                namespace=namespace,
                released_at__isnull=True,
            ),
            lookup="source_page",
        )
        .annotate(resolved=_active_title())
        .filter(resolved=False)
        .values("namespace", "normalized_title")
        .annotate(
            total=Count("id"),
            pages=Count("source_page", distinct=True),
            display=Min("display_title"),
        )
        .order_by("-total", "normalized_title")
    )


def _wanted_row(row, user) -> list[dict[str, str]]:
    """Return title and count cells for a wanted report row."""
    return [
        title_cell(row["namespace"], row["display"]),
        number_cell(row["total"]),
        number_cell(row["pages"]),
    ]


WANTED_PAGES = Listing(
    slug="wanted-pages",
    title="Wanted pages",
    description="Linked main-namespace titles that do not exist.",
    section="links",
    columns=(
        Column("title", "Title", "title"),
        Column("links", "Links", "number"),
        Column("pages", "Pages", "number"),
    ),
    source=lambda request, params: _wanted_links(request.user, LinkBinding.KIND_LINK, 0),
    row=_wanted_row,
)

WANTED_TEMPLATES = Listing(
    slug="wanted-templates",
    title="Wanted templates",
    description="Transcluded template titles that do not exist.",
    section="links",
    columns=(
        Column("title", "Template", "title"),
        Column("links", "Transclusions", "number"),
        Column("pages", "Pages", "number"),
    ),
    source=lambda request, params: _wanted_links(
        request.user, LinkBinding.KIND_TRANSCLUSION, TEMPLATE
    ),
    row=_wanted_row,
)

WANTED_CATEGORIES = Listing(
    slug="wanted-categories",
    title="Wanted categories",
    description="Category memberships whose category page does not exist.",
    section="links",
    columns=(
        Column("title", "Category", "title"),
        Column("members", "Members", "number"),
    ),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            CategoryBinding.objects.filter(
                namespace=CATEGORY,
                released_at__isnull=True,
            ),
            lookup="page",
        )
        .annotate(resolved=_active_title())
        .filter(resolved=False)
        .values("namespace", "normalized_title")
        .annotate(total=Count("id"), display=Min("display_title"))
        .order_by("-total", "normalized_title")
    ),
    row=lambda row, user: [
        title_cell(row["namespace"], row["display"]),
        number_cell(row["total"]),
    ],
)


def _wanted_files(request, params):
    """Return active file references that have no file record."""
    known = {file_key(file.title) for file in File.objects.filter(is_deleted=False)}
    usage = (
        apply_visibility(
            request.user,
            FileUsageBinding.objects.filter(namespace=FILE, released_at__isnull=True),
            lookup="page",
        )
        .values("normalized_title")
        .annotate(total=Count("page", distinct=True), display=Min("display_title"))
        .order_by("-total", "normalized_title")
    )
    return [row for row in usage if row["normalized_title"] not in known]


WANTED_FILES = Listing(
    slug="wanted-files",
    title="Wanted files",
    description="File links whose file does not exist.",
    section="links",
    columns=(
        Column("file", "File", "title"),
        Column("pages", "Pages", "number"),
    ),
    source=_wanted_files,
    row=lambda row, user: [title_cell(FILE, row["display"]), number_cell(row["total"])],
)


def _normalized_target(value: str):
    """Return a normalized main-namespace title, or ``None``."""
    if not value.strip():
        return None
    try:
        return normalize_title(value, 0)
    except InvalidTitle:
        return None


def _what_links_here(request, params):
    """Return visible pages linking to the requested title."""
    target = _normalized_target(params.get("title", ""))
    if target is None:
        return LinkBinding.objects.none()
    return (
        apply_visibility(
            request.user,
            LinkBinding.objects.filter(
                kind=LinkBinding.KIND_LINK,
                namespace=target.namespace,
                normalized_title=target.key,
                released_at__isnull=True,
            ),
            lookup="source_page",
        )
        .select_related("source_page")
        .prefetch_related(active_primary_bindings_prefetch("source_page__title_bindings"))
        .order_by("source_page_id")
    )


WHAT_LINKS_HERE = Listing(
    slug="what-links-here",
    title="What links here",
    description="Pages that link to the requested title.",
    section="links",
    columns=(Column("source", "Page", "page"),),
    source=_what_links_here,
    row=lambda binding, user: [page_cell(binding.source_page)],
    params=(Param("title", "Title"),),
    empty_message="No pages link here.",
)

MOST_LINKED_PAGES = Listing(
    slug="most-linked-pages",
    title="Most linked pages",
    description="Existing titles with the most inbound links.",
    section="links",
    columns=(
        Column("title", "Title", "title"),
        Column("links", "Links", "number"),
    ),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            LinkBinding.objects.filter(
                kind=LinkBinding.KIND_LINK,
                released_at__isnull=True,
            ),
            lookup="source_page",
        )
        .annotate(resolved=_active_title())
        .filter(resolved=True)
        .values("namespace", "normalized_title")
        .annotate(total=Count("id"), display=Min("display_title"))
        .order_by("-total", "normalized_title")
    ),
    row=lambda row, user: [title_cell(row["namespace"], row["display"]), number_cell(row["total"])],
)


def _related_changes(request, params):
    """Return recent revisions to pages linked from the requested page."""
    target = _normalized_target(params.get("title", ""))
    if target is None:
        return Revision.objects.none()
    try:
        resolution = resolve_title(params.get("title", ""))
    except (InvalidTitle, PageNotFound, RedirectLoop):
        return Revision.objects.none()
    if not can(request.user, "read", resolution.page):
        return Revision.objects.none()

    pairs = list(
        LinkBinding.objects.filter(
            source_page=resolution.page,
            kind=LinkBinding.KIND_LINK,
            released_at__isnull=True,
        ).values_list("namespace", "normalized_title")
    )
    if not pairs:
        return Revision.objects.none()
    page_ids: set[int] = set()
    for start in range(0, len(pairs), 200):
        query = Q()
        for namespace, key in pairs[start : start + 200]:
            query |= Q(namespace=namespace, normalized_title=key)
        page_ids.update(
            TitleBinding.objects.filter(query, released_at__isnull=True).values_list(
                "page_id", flat=True
            )
        )
    visible_ids = apply_visibility(request.user, Page.objects.filter(pk__in=page_ids)).values("pk")
    return (
        Revision.objects.filter(
            page_id__in=visible_ids,
            deleted=False,
            suppressed=False,
            created_at__gte=timezone.now() - timedelta(days=30),
        )
        .select_related("page", "author")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        .order_by("-created_at", "-pk")
    )


RELATED_CHANGES = Listing(
    slug="related-changes",
    title="Related changes",
    description="Recent changes to pages linked from the requested page.",
    section="links",
    columns=(
        Column("revision", "Revision", "revision"),
        Column("page", "Page", "page"),
        Column("when", "When", "datetime"),
    ),
    source=_related_changes,
    row=lambda revision, user: [
        revision_cell(revision.pk),
        page_cell(revision.page),
        datetime_cell(revision.created_at),
    ],
    params=(Param("title", "Title"),),
    empty_message="No linked changes in the last 30 days.",
)


def _external_links(request, params):
    """Return visible external links matching the query."""
    query = params.get("q", "")
    if not query:
        return ExternalLinkBinding.objects.none()
    return (
        apply_visibility(
            request.user,
            ExternalLinkBinding.objects.filter(released_at__isnull=True, url__icontains=query),
            lookup="source_page",
        )
        .select_related("source_page")
        .prefetch_related(active_primary_bindings_prefetch("source_page__title_bindings"))
        .order_by("url", "pk")
    )


EXTERNAL_LINK_SEARCH = Listing(
    slug="external-link-search",
    title="External link search",
    description="External URLs whose address contains the query.",
    section="links",
    columns=(
        Column("url", "URL", "url"),
        Column("source", "Page", "page"),
    ),
    source=_external_links,
    row=lambda binding, user: [
        url_cell(binding.url, binding.url),
        page_cell(binding.source_page),
    ],
    params=(Param("q", "URL contains"),),
    empty_message="No matching external links.",
)

LONELY_TALK_PAGES = Listing(
    slug="lonely-talk-pages",
    title="Lonely talk pages",
    description="Talk pages that no other page links to.",
    section="links",
    columns=(
        Column("title", "Title", "page"),
        Column("created", "Created", "datetime"),
    ),
    source=lambda request, params: lonely_page_queryset(request.user, TALK_NAMESPACES),
    row=lambda page, user: [page_cell(page), datetime_cell(page.created_at)],
)


def _interwiki_prefix_keys() -> list[str]:
    """Return normalized prefix keys used at the start of interwiki links."""
    return [row.prefix.casefold().replace("_", " ") for row in InterwikiPrefix.objects.all()]


def _without_interwiki(request, params):
    """Return visible live pages that have no active interwiki-prefixed link.

    Interwiki targets are projected into ``LinkBinding`` like any other
    ``[[prefix:Target]]`` link; a registered prefix distinguishes them from local
    titles. When the interwiki map is empty every page qualifies.
    """
    prefixes = _interwiki_prefix_keys()
    queryset = apply_visibility(
        request.user,
        Page.objects.filter(is_deleted=False, redirect_target__isnull=True),
    )
    namespace = params.get("namespace", "")
    if namespace.isdigit():
        queryset = queryset.filter(namespace=int(namespace))
    if prefixes:
        interwiki = Q()
        for prefix in prefixes:
            interwiki |= Q(normalized_title__startswith=f"{prefix}:")
        has_interwiki = Exists(
            LinkBinding.objects.filter(
                source_page=OuterRef("pk"),
                kind=LinkBinding.KIND_LINK,
                released_at__isnull=True,
            ).filter(interwiki)
        )
        queryset = queryset.annotate(has_interwiki=has_interwiki).filter(has_interwiki=False)
    return queryset.prefetch_related(active_primary_bindings_prefetch()).order_by("namespace", "pk")


WITHOUT_INTERWIKI = Listing(
    slug="without-interwiki",
    title="Pages without interwiki",
    description="Pages that contain no link to a registered interwiki prefix.",
    section="links",
    columns=(Column("title", "Title", "page"),),
    source=_without_interwiki,
    row=lambda page, user: [page_cell(page)],
    params=(Param("namespace", "Namespace", max_length=3),),
    empty_message="Every page has an interwiki link.",
)


CATALOG: dict[str, Listing] = {
    listing.slug: listing
    for listing in (
        WANTED_PAGES,
        WANTED_TEMPLATES,
        WANTED_CATEGORIES,
        WANTED_FILES,
        WHAT_LINKS_HERE,
        MOST_LINKED_PAGES,
        RELATED_CHANGES,
        EXTERNAL_LINK_SEARCH,
        LONELY_TALK_PAGES,
        WITHOUT_INTERWIKI,
    )
}
"""Listings owned by this module, keyed by route slug."""
