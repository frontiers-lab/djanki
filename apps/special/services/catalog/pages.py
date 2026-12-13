"""Page-related special-page listings."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db.models import Count, Exists, F, OuterRef, Prefetch, Q, QuerySet, Subquery
from django.urls import reverse
from django.utils import timezone

from apps.core.constants import ProtectionAction, ProtectionLevel, SlotRole
from apps.core.models.link_binding import LinkBinding
from apps.core.models.page import Page
from apps.core.models.protection import PageProtection, ProtectionLog
from apps.core.models.revision import Revision
from apps.core.models.slot import RevisionSlot
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import CATEGORY, namespace_name
from apps.core.permissions import can_view_deleted
from apps.core.selectors import active_primary_bindings_prefetch
from apps.property.models.category import CategoryBinding
from apps.special.services.cells import (
    datetime_cell,
    number_cell,
    page_cell,
    page_url,
    revision_cell,
    text_cell,
    title_cell,
    url_cell,
)
from apps.special.services.listings import Column, Listing, Param
from apps.special.services.visibility import apply_visibility
from apps.user.models.block import Block

PROTECTED_LEVELS = (ProtectionLevel.AUTOCONFIRMED, ProtectionLevel.SYSOP)
"""Protection levels that count as restricted."""


def _active_protection_filter() -> Q:
    """Return the predicate for unexpired protection rows."""
    return Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())


NEW_PAGES = Listing(
    slug="new-pages",
    title="New pages",
    description="Newest live pages, most recent first.",
    section="pages",
    columns=(
        Column("title", "Title", "page"),
        Column("created", "Created", "datetime"),
    ),
    source=lambda request, params: (
        apply_visibility(request.user, Page.objects.filter(is_deleted=False))
        .select_related("current_revision")
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("-created_at", "-pk")
    ),
    row=lambda page, user: [page_cell(page), datetime_cell(page.created_at)],
)


def _broken_redirects(request, params):
    """Return live redirects whose target is deleted, self, or has no active title."""
    active_primary = TitleBinding.objects.filter(
        page_id=OuterRef("redirect_target_id"),
        is_primary=True,
        released_at__isnull=True,
    )
    return (
        apply_visibility(
            request.user,
            Page.objects.filter(is_deleted=False, redirect_target__isnull=False),
        )
        .filter(
            Q(redirect_target__is_deleted=True)
            | Q(redirect_target_id=F("pk"))
            | ~Exists(active_primary)
        )
        .select_related("redirect_target")
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    )


BROKEN_REDIRECTS = Listing(
    slug="broken-redirects",
    title="Broken redirects",
    description="Redirects whose target is missing or deleted.",
    section="maintenance",
    columns=(
        Column("redirect", "Redirect", "page"),
        Column("target", "Target", "title"),
    ),
    source=_broken_redirects,
    row=lambda page, user: [page_cell(page), text_cell("missing")],
)


def lonely_page_queryset(user, namespaces: tuple[int, ...]):
    """Return visible live pages in ``namespaces`` with no inbound link."""
    page_key = Subquery(
        TitleBinding.objects.filter(
            page_id=OuterRef("pk"),
            is_primary=True,
            released_at__isnull=True,
        ).values("normalized_title")[:1]
    )
    inbound = LinkBinding.objects.filter(
        kind=LinkBinding.KIND_LINK,
        namespace=OuterRef("namespace"),
        normalized_title=OuterRef("key"),
        released_at__isnull=True,
        source_page__is_deleted=False,
    ).exclude(source_page_id=OuterRef("pk"))
    return (
        apply_visibility(
            user,
            Page.objects.filter(
                is_deleted=False,
                namespace__in=namespaces,
                redirect_target__isnull=True,
            ),
        )
        .annotate(key=page_key)
        .filter(key__isnull=False)
        .annotate(has_inbound=Exists(inbound))
        .filter(has_inbound=False)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    )


def _lonely_pages(request, params):
    """Return lonely main-namespace pages."""
    return lonely_page_queryset(request.user, (0,))


LONELY_PAGES = Listing(
    slug="lonely-pages",
    title="Lonely pages",
    description="Pages that no other page links to.",
    section="maintenance",
    columns=(
        Column("title", "Title", "page"),
        Column("created", "Created", "datetime"),
    ),
    source=_lonely_pages,
    row=lambda page, user: [page_cell(page), datetime_cell(page.created_at)],
)


def _active_blocks(request, params):
    """Return active blocks, optionally filtered by target kind or autoblock."""
    queryset = Block.active()
    target = params.get("target", "")
    if target == "user":
        queryset = queryset.filter(target__isnull=False)
    elif target == "ip":
        queryset = queryset.filter(target_ip__isnull=False)
    elif target == "range":
        queryset = queryset.exclude(target_range="")
    if params.get("autoblock") == "1":
        queryset = queryset.filter(autoblock=True)
    return (
        queryset.select_related("target")
        .prefetch_related("restrictions")
        .order_by("-start_at", "-pk")
    )


def _block_flags(block: Block) -> str:
    """Return compact badges for the block list."""
    flags = []
    for restriction in block.restriction_summary:
        flags.append(f"{restriction['kind']}: {restriction['value']}")
    if block.hide_user:
        flags.append("hidden")
    if block.noemail:
        flags.append("no email")
    if block.allow_usertalk:
        flags.append("talk allowed")
    if block.soft:
        flags.append("soft")
    return ", ".join(flags) or "—"


BLOCKS = Listing(
    slug="blocks",
    title="Active blocks",
    description="User, IP and range blocks currently in force.",
    section="users",
    columns=(
        Column("target", "Target", "text"),
        Column("flags", "Restrictions", "text"),
        Column("reason", "Reason", "text"),
        Column("issuer", "Issued by", "text"),
        Column("start", "Start", "datetime"),
        Column("expiry", "Expiry", "datetime"),
        Column("unblock", "Unblock", "text"),
    ),
    source=_active_blocks,
    row=lambda block, user: [
        url_cell(
            block.display_target_for(user),
            f"{reverse('wiki-special-unblock')}?id={block.pk}",
        ),
        text_cell(_block_flags(block)),
        text_cell(block.reason or "—"),
        text_cell(block.blocked_by_name or "—"),
        datetime_cell(block.start_at),
        datetime_cell(block.expires_at) if block.expires_at else text_cell("indefinite"),
        url_cell("Unblock", f"{reverse('wiki-special-unblock')}?id={block.pk}"),
    ],
    params=(
        Param("target", "Target"),
        Param("autoblock", "Autoblock", max_length=1),
    ),
    required_action="block",
)


def _normalized_prefix(value: str) -> str:
    """Return a normalized title prefix for the all-pages filter."""
    return " ".join(value.replace("_", " ").split()).casefold()


def _all_pages(request, params):
    """Return active primary titles, optionally filtered by prefix and namespace."""
    queryset = TitleBinding.objects.filter(
        is_primary=True,
        released_at__isnull=True,
        page__is_deleted=False,
    )
    prefix = params.get("prefix", "")
    if prefix:
        queryset = queryset.filter(normalized_title__startswith=_normalized_prefix(prefix))
    namespace = params.get("namespace", "")
    if namespace.isdigit():
        queryset = queryset.filter(namespace=int(namespace))
    return (
        apply_visibility(request.user, queryset, lookup="page")
        .select_related("page")
        .order_by("namespace", "normalized_title")
    )


ALL_PAGES = Listing(
    slug="all-pages",
    title="All pages",
    description="Active primary titles, alphabetical.",
    section="pages",
    columns=(Column("title", "Title", "title"),),
    source=_all_pages,
    row=lambda binding, user: [title_cell(binding.namespace, binding.display_title)],
    params=(Param("prefix", "Prefix"), Param("namespace", "Namespace", max_length=3)),
)


def _redirect_row(page: Page, user) -> list[dict[str, str]]:
    """Return the source and target cells for one redirect."""
    target = page.redirect_target
    if target is not None and target.primary_title:
        return [page_cell(page), page_cell(target)]
    return [page_cell(page), text_cell("missing")]


def _visible_redirects(user, queryset: QuerySet) -> QuerySet:
    """Apply visibility to the redirect page itself and to its target."""
    return apply_visibility(user, apply_visibility(user, queryset), lookup="redirect_target")


REDIRECTS = Listing(
    slug="redirects",
    title="Redirects",
    description="Live redirect pages and their targets.",
    section="pages",
    columns=(Column("source", "Redirect", "page"), Column("target", "Target", "page")),
    source=lambda request, params: (
        _visible_redirects(
            request.user,
            Page.objects.filter(is_deleted=False, redirect_target__isnull=False),
        )
        .select_related("redirect_target")
        .prefetch_related(
            active_primary_bindings_prefetch(),
            active_primary_bindings_prefetch("redirect_target__title_bindings"),
        )
        .order_by("pk")
    ),
    row=_redirect_row,
)

DOUBLE_REDIRECTS = Listing(
    slug="double-redirects",
    title="Double redirects",
    description="Redirects whose target is itself a redirect.",
    section="maintenance",
    columns=(Column("source", "Redirect", "page"), Column("target", "Target", "page")),
    source=lambda request, params: (
        _visible_redirects(
            request.user,
            Page.objects.filter(
                is_deleted=False,
                redirect_target__isnull=False,
                redirect_target__redirect_target__isnull=False,
            ),
        )
        .select_related("redirect_target")
        .prefetch_related(
            active_primary_bindings_prefetch(),
            active_primary_bindings_prefetch("redirect_target__title_bindings"),
        )
        .order_by("pk")
    ),
    row=_redirect_row,
)


def _protection_summary(page: Page) -> str:
    """Return a compact active-protection summary for a page."""
    rows = [row for row in page.protections.all() if row.is_active and row.level != "open"]
    return ", ".join(f"{row.action}:{row.level}" for row in rows) or "—"


PROTECTED_PAGES = Listing(
    slug="protected-pages",
    title="Protected pages",
    description="Pages with active protection rows.",
    section="pages",
    columns=(
        Column("page", "Page", "page"),
        Column("action", "Action", "text"),
        Column("level", "Level", "text"),
        Column("expiry", "Expiry", "datetime"),
    ),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            PageProtection.objects.filter(
                level__in=PROTECTED_LEVELS,
                page__is_deleted=False,
            ),
            lookup="page",
        )
        .filter(_active_protection_filter())
        .select_related("page")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        .order_by("page_id", "action")
    ),
    row=lambda protection, user: [
        page_cell(protection.page),
        text_cell(protection.action),
        text_cell(protection.level),
        datetime_cell(protection.expires_at) if protection.expires_at else text_cell("indefinite"),
    ],
)

PROTECTED_TITLES = Listing(
    slug="protected-titles",
    title="Protected titles",
    description="Active titles whose page is protected.",
    section="pages",
    columns=(
        Column("title", "Title", "title"),
        Column("protection", "Protection", "text"),
    ),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            TitleBinding.objects.filter(
                is_primary=True,
                released_at__isnull=True,
                page__is_deleted=False,
                page__protections__level__in=PROTECTED_LEVELS,
            ),
            lookup="page",
        )
        .filter(
            Q(page__protections__expires_at__isnull=True)
            | Q(page__protections__expires_at__gt=timezone.now())
        )
        .select_related("page")
        .prefetch_related("page__protections")
        .distinct()
        .order_by("namespace", "normalized_title")
    ),
    row=lambda binding, user: [
        title_cell(binding.namespace, binding.display_title),
        text_cell(_protection_summary(binding.page)),
    ],
)


def _page_size_subquery():
    """Return a subquery for the current main-slot content size."""
    return Subquery(
        RevisionSlot.objects.filter(
            revision=OuterRef("current_revision"),
            role=SlotRole.MAIN,
        ).values("content__size")[:1]
    )


def _sized_pages(user, descending: bool):
    """Return visible, live non-redirect pages with a main-slot size annotation."""
    order = "-size" if descending else "size"
    return (
        apply_visibility(
            user,
            Page.objects.filter(is_deleted=False, redirect_target__isnull=True),
        )
        .annotate(size=_page_size_subquery())
        .filter(size__isnull=False)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by(order, "pk")
    )


SHORT_PAGES = Listing(
    slug="short-pages",
    title="Short pages",
    description="Pages by ascending main-slot size.",
    section="pages",
    columns=(Column("title", "Title", "page"), Column("size", "Bytes", "number")),
    source=lambda request, params: _sized_pages(request.user, False),
    row=lambda page, user: [page_cell(page), number_cell(page.size)],
)

LONG_PAGES = Listing(
    slug="long-pages",
    title="Long pages",
    description="Pages by descending main-slot size.",
    section="pages",
    columns=(Column("title", "Title", "page"), Column("size", "Bytes", "number")),
    source=lambda request, params: _sized_pages(request.user, True),
    row=lambda page, user: [page_cell(page), number_cell(page.size)],
)

MOST_REVISIONS = Listing(
    slug="most-revisions",
    title="Most revisions",
    description="Pages with the most edits.",
    section="pages",
    columns=(Column("title", "Title", "page"), Column("revisions", "Revisions", "number")),
    source=lambda request, params: (
        apply_visibility(request.user, Page.objects.filter(is_deleted=False))
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("-revision_count", "pk")
    ),
    row=lambda page, user: [page_cell(page), number_cell(page.revision_count)],
)

MOST_CATEGORIES = Listing(
    slug="most-categories",
    title="Most categories",
    description="Pages with the most active category memberships.",
    section="pages",
    columns=(Column("title", "Title", "page"), Column("categories", "Categories", "number")),
    source=lambda request, params: (
        apply_visibility(request.user, Page.objects.filter(is_deleted=False))
        .annotate(
            category_count=Count(
                "category_bindings",
                filter=Q(category_bindings__released_at__isnull=True),
            )
        )
        .filter(category_count__gt=0)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("-category_count", "pk")
    ),
    row=lambda page, user: [page_cell(page), number_cell(page.category_count)],
)

UNCATEGORIZED_PAGES = Listing(
    slug="uncategorized-pages",
    title="Uncategorized pages",
    description="Main-namespace pages without an active category.",
    section="pages",
    columns=(Column("title", "Title", "page"),),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            Page.objects.filter(is_deleted=False, namespace=0, redirect_target__isnull=True),
        )
        .annotate(
            has_category=Exists(
                CategoryBinding.objects.filter(
                    page=OuterRef("pk"),
                    released_at__isnull=True,
                )
            )
        )
        .filter(has_category=False)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    ),
    row=lambda page, user: [page_cell(page)],
)


def _namespace_filter(queryset, params: dict[str, str]):
    """Restrict a page queryset to ``params['namespace']`` when it is numeric."""
    namespace = params.get("namespace", "")
    if namespace.isdigit():
        return queryset.filter(namespace=int(namespace))
    return queryset


def _prefix_index(request, params):
    """Return active primary titles matching the prefix and namespace filters."""
    queryset = TitleBinding.objects.filter(
        is_primary=True,
        released_at__isnull=True,
        page__is_deleted=False,
    )
    prefix = params.get("prefix", "")
    if prefix:
        queryset = queryset.filter(normalized_title__startswith=_normalized_prefix(prefix))
    namespace = params.get("namespace", "")
    if namespace.isdigit():
        queryset = queryset.filter(namespace=int(namespace))
    return (
        apply_visibility(request.user, queryset, lookup="page")
        .select_related("page")
        .order_by("namespace", "normalized_title")
    )


PREFIX_INDEX = Listing(
    slug="prefix-index",
    title="Prefix index",
    description="Active titles whose normalized key starts with the prefix.",
    section="pages",
    columns=(Column("title", "Title", "title"),),
    source=_prefix_index,
    row=lambda binding, user: [title_cell(binding.namespace, binding.display_title)],
    params=(Param("prefix", "Prefix"), Param("namespace", "Namespace", max_length=3)),
    empty_message="No titles match this prefix.",
)


def _ancient_pages(request, params):
    """Return visible live pages ordered by creation time, oldest first."""
    queryset = apply_visibility(request.user, Page.objects.filter(is_deleted=False))
    return (
        _namespace_filter(queryset, params)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("created_at", "pk")
    )


ANCIENT_PAGES = Listing(
    slug="ancient-pages",
    title="Ancient pages",
    description="Pages that were created longest ago.",
    section="pages",
    columns=(Column("title", "Title", "page"), Column("created", "Created", "datetime")),
    source=_ancient_pages,
    row=lambda page, user: [page_cell(page), datetime_cell(page.created_at)],
    params=(Param("namespace", "Namespace", max_length=3),),
)


def _fewest_revisions(request, params):
    """Return visible live pages ordered by their revision count, lowest first."""
    queryset = apply_visibility(request.user, Page.objects.filter(is_deleted=False))
    return (
        _namespace_filter(queryset, params)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("revision_count", "pk")
    )


FEWEST_REVISIONS = Listing(
    slug="fewest-revisions",
    title="Fewest revisions",
    description="Pages with the smallest edit history.",
    section="pages",
    columns=(Column("title", "Title", "page"), Column("revisions", "Revisions", "number")),
    source=_fewest_revisions,
    row=lambda page, user: [page_cell(page), number_cell(page.revision_count)],
    params=(Param("namespace", "Namespace", max_length=3),),
)


def _deadend_pages(request, params):
    """Return visible live non-redirect pages with no active outbound link."""
    outbound = Exists(
        LinkBinding.objects.filter(
            source_page=OuterRef("pk"),
            kind=LinkBinding.KIND_LINK,
            released_at__isnull=True,
        )
    )
    queryset = apply_visibility(
        request.user,
        Page.objects.filter(is_deleted=False, redirect_target__isnull=True),
    )
    return (
        _namespace_filter(queryset, params)
        .annotate(has_outbound=outbound)
        .filter(has_outbound=False)
        .prefetch_related(active_primary_bindings_prefetch())
        .order_by("pk")
    )


DEADEND_PAGES = Listing(
    slug="deadend-pages",
    title="Dead-end pages",
    description="Pages that do not link to any other page.",
    section="maintenance",
    columns=(Column("title", "Title", "page"), Column("created", "Created", "datetime")),
    source=_deadend_pages,
    row=lambda page, user: [page_cell(page), datetime_cell(page.created_at)],
    params=(Param("namespace", "Namespace", max_length=3),),
)

PAGE_PROP_KEYS = {
    "defaultsort": "default_sort_key",
    "displaytitle": "display_title",
}
"""Narrow page-property projection supported without a dedicated props table."""


def _pages_with_prop(request, params):
    """Return visible pages whose current properties slot sets the requested prop.

    Djanki stores page properties in the JSON properties slot rather than a
    MediaWiki-style ``page_props`` table. This listing therefore supports the two
    persisted keys that matter for navigation: ``defaultsort``
    (``default_sort_key``) and the optional ``displaytitle`` key when a renderer
    has written it. Unknown property names return no rows.
    """
    prop = (params.get("prop") or "defaultsort").strip().casefold()
    key = PAGE_PROP_KEYS.get(prop)
    if key is None:
        return []

    queryset = apply_visibility(
        request.user,
        Page.objects.filter(is_deleted=False),
    ).filter(
        current_revision__slots__role=SlotRole.PROPERTIES,
        current_revision__slots__content__data__contains=f'"{key}":',
    )
    if key == "default_sort_key":
        queryset = queryset.exclude(current_revision__slots__content__data__contains=f'"{key}":""')
    queryset = (
        queryset.select_related("current_revision")
        .prefetch_related(
            Prefetch(
                "current_revision__slots",
                queryset=RevisionSlot.objects.select_related("content").filter(
                    role=SlotRole.PROPERTIES
                ),
                to_attr="property_slots",
            ),
            active_primary_bindings_prefetch(),
        )
        .distinct()
        .order_by("namespace", "pk")
    )

    rows: list[dict[str, Any]] = []
    for page in queryset:
        revision = page.current_revision
        slots = getattr(revision, "property_slots", []) if revision is not None else []
        if not slots:
            continue
        try:
            data = json.loads(slots[0].content.data)
        except (TypeError, ValueError):
            continue
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            rows.append({"page": page, "prop": prop, "value": value})
    return rows


PAGES_WITH_PROP = Listing(
    slug="pages-with-prop",
    title="Pages with property",
    description="Pages whose properties slot sets displaytitle or defaultsort.",
    section="pages",
    columns=(
        Column("title", "Title", "page"),
        Column("prop", "Property", "text"),
        Column("value", "Value", "text"),
    ),
    source=_pages_with_prop,
    row=lambda row, user: [
        page_cell(row["page"]),
        text_cell(row["prop"]),
        text_cell(row["value"]),
    ],
    params=(Param("prop", "Property"),),
    empty_message="No pages carry that property.",
)


def _unpatrolled_pages(request, params):
    """Return unpatrolled current revisions that the caller may review."""
    queryset = Revision.objects.filter(
        patrolled=False,
        deleted=False,
        page__is_deleted=False,
        page__current_revision=F("pk"),
    )
    queryset = apply_visibility(request.user, queryset, lookup="page")
    namespace = params.get("namespace", "")
    if namespace.isdigit():
        queryset = queryset.filter(page__namespace=int(namespace))
    return (
        queryset.select_related("page", "author")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        .order_by("created_at", "pk")
    )


UNPATROLLED_PAGES = Listing(
    slug="unpatrolled-pages",
    title="Unpatrolled pages",
    description="Current revisions waiting for patrol review.",
    section="maintenance",
    columns=(
        Column("revision", "Revision", "revision"),
        Column("page", "Page", "page"),
        Column("author", "Author", "text"),
        Column("when", "When", "datetime"),
    ),
    source=_unpatrolled_pages,
    row=lambda revision, user: [
        revision_cell(revision.pk),
        page_cell(revision.page),
        text_cell(revision.author_name or "—"),
        datetime_cell(revision.created_at),
    ],
    params=(Param("namespace", "Namespace", max_length=3),),
    required_action="patrol",
)


CATEGORIES = Listing(
    slug="categories",
    title="Categories",
    description="Category pages with active member counts.",
    section="pages",
    columns=(Column("title", "Title", "title"), Column("members", "Members", "number")),
    source=lambda request, params: (
        apply_visibility(
            request.user,
            TitleBinding.objects.filter(
                namespace=CATEGORY,
                is_primary=True,
                released_at__isnull=True,
                page__is_deleted=False,
            ),
            lookup="page",
        )
        .annotate(
            members=Subquery(
                CategoryBinding.objects.filter(
                    namespace=CATEGORY,
                    normalized_title=OuterRef("normalized_title"),
                    released_at__isnull=True,
                )
                .values("normalized_title")
                .annotate(total=Count("id"))
                .values("total")[:1]
            )
        )
        .order_by("-members", "normalized_title")
    ),
    row=lambda binding, user: [
        title_cell(binding.namespace, binding.display_title),
        number_cell(binding.members or 0),
    ],
)


def category_tree_nodes(user, max_depth: int = 5) -> list[dict]:
    """Return visible category pages nested under their parent categories."""
    bindings = (
        apply_visibility(
            user,
            CategoryBinding.objects.filter(
                released_at__isnull=True,
                page__is_deleted=False,
                page__namespace=CATEGORY,
            ),
            lookup="page",
        )
        .select_related("page")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
    )
    children: dict[str, set[str]] = {}
    names: set[str] = set()
    for binding in bindings:
        child = binding.page.primary_title
        if not child:
            continue
        parent = binding.display_title
        children.setdefault(parent, set()).add(child)
        names.update((parent, child))

    visited: set[str] = set()

    def build(name: str, depth: int, seen: frozenset[str]) -> dict[str, Any]:
        visited.add(name)
        node: dict[str, Any] = {
            "title": name,
            "url": page_url(CATEGORY, name),
            "children": [],
        }
        if depth < max_depth:
            node["children"] = [
                build(child, depth + 1, seen | {name})
                for child in sorted(children.get(name, set()))
                if child not in seen
            ]
        return node

    roots = sorted(name for name in names if not any(name in kids for kids in children.values()))
    nodes = [build(root, 0, frozenset()) for root in roots]
    nodes.extend(build(name, 0, frozenset()) for name in sorted(names - visited))
    return nodes


def _protection_warning_days() -> int:
    """Return the configured protection-expiry warning window in days."""
    raw = getattr(settings, "DJANKI_PROTECTION_EXPIRY_WARNING_DAYS", 7)
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 7


def _protection_log(request, params):
    """Return protection changes with page visibility and the listing filters."""
    queryset = ProtectionLog.objects.all()
    if not can_view_deleted(request.user):
        # Delete-capable admins may audit removals; everyone else never sees them.
        queryset = queryset.filter(page__is_deleted=False)
    queryset = (
        queryset.select_related("page", "changed_by")
        .prefetch_related(active_primary_bindings_prefetch("page__title_bindings"))
        .order_by("-changed_at", "-id")
    )
    queryset = apply_visibility(request.user, queryset, lookup="page")

    page_filter = params.get("page", "")
    if page_filter:
        queryset = queryset.filter(
            page__title_bindings__is_primary=True,
            page__title_bindings__released_at__isnull=True,
            page__title_bindings__normalized_title__contains=_normalized_prefix(page_filter),
        ).distinct()

    action = params.get("action", "")
    if action in ProtectionAction.values:
        queryset = queryset.filter(action=action)
    level = params.get("level", "")
    if level in ProtectionLevel.values:
        queryset = queryset.filter(new_level=level)

    expiry = params.get("expiry", "")
    now = timezone.now()
    if expiry == "indefinite":
        queryset = queryset.filter(expires_at__isnull=True)
    elif expiry == "expired":
        queryset = queryset.filter(expires_at__lte=now)
    elif expiry == "active":
        queryset = queryset.filter(expires_at__gt=now)
    elif expiry == "soon":
        queryset = queryset.filter(
            expires_at__gt=now,
            expires_at__lte=now + timedelta(days=_protection_warning_days()),
        )

    performer = params.get("performer", "")
    if performer:
        queryset = queryset.filter(
            Q(changed_by_name__icontains=performer) | Q(changed_by__username__icontains=performer)
        ).distinct()
    return queryset


PROTECTION_LOG = Listing(
    slug="protection-log",
    title="Protection log",
    description="Page protection changes, newest first.",
    section="pages",
    columns=(
        Column("page", "Page", "page"),
        Column("action", "Action", "text"),
        Column("levels", "Level change", "text"),
        Column("cascade", "Cascade", "text"),
        Column("expiry", "Expiry", "datetime"),
        Column("performer", "Performed by", "text"),
        Column("reason", "Reason", "text"),
        Column("when", "When", "datetime"),
    ),
    source=_protection_log,
    row=lambda log, user: [
        page_cell(log.page),
        text_cell(log.action),
        text_cell(f"{log.old_level} → {log.new_level}"),
        text_cell("yes" if log.new_cascade else "no"),
        datetime_cell(log.expires_at) if log.expires_at else text_cell("indefinite"),
        text_cell(log.changed_by_name or "—"),
        text_cell(log.reason or "—"),
        datetime_cell(log.changed_at),
    ],
    params=(
        Param("page", "Page title"),
        Param("action", "Action", max_length=16),
        Param("level", "Level", max_length=16),
        Param("expiry", "Expiry state", max_length=16),
        Param("performer", "Performer", max_length=150),
    ),
    empty_message="No protection changes match these filters.",
)


def _deleted_pages(request, params):
    """Return soft-deleted pages with their latest primary title for restoration."""
    latest_title = TitleBinding.objects.filter(
        page_id=OuterRef("pk"),
        is_primary=True,
    ).order_by("-id")
    queryset = Page.objects.filter(is_deleted=True).annotate(
        deleted_title=Subquery(latest_title.values("display_title")[:1]),
        deleted_title_key=Subquery(latest_title.values("normalized_title")[:1]),
    )
    prefix = _normalized_prefix(params.get("prefix", ""))
    if prefix:
        queryset = queryset.filter(deleted_title_key__startswith=prefix)
    return queryset.order_by("-updated_at", "-pk")


def _deleted_page_row(page: Page, user) -> list[dict[str, str]]:
    """Return the title, deletion time and restore link for one deleted page."""
    deleted_title = getattr(page, "deleted_title", None)
    title = deleted_title or f"Page {page.pk}"
    namespace = namespace_name(page.namespace)
    full_title = f"{namespace}:{title}" if namespace else title
    restore = (
        url_cell(
            "Restore",
            reverse("wiki-undelete", kwargs={"title": full_title}),
        )
        if deleted_title
        else text_cell("—")
    )
    return [text_cell(title), datetime_cell(page.updated_at), restore]


DELETED_PAGES = Listing(
    slug="deleted-pages",
    title="Deleted pages",
    description="Soft-deleted pages that an administrator can restore, newest first.",
    section="pages",
    columns=(
        Column("title", "Title", "text"),
        Column("deleted", "Deleted at", "datetime"),
        Column("restore", "Restore", "text"),
    ),
    source=_deleted_pages,
    row=_deleted_page_row,
    params=(Param("prefix", "Title prefix"),),
    empty_message="No deleted pages match this filter.",
    required_action="delete",
)


CATALOG: dict[str, Listing] = {
    NEW_PAGES.slug: NEW_PAGES,
    DELETED_PAGES.slug: DELETED_PAGES,
    BROKEN_REDIRECTS.slug: BROKEN_REDIRECTS,
    LONELY_PAGES.slug: LONELY_PAGES,
    BLOCKS.slug: BLOCKS,
    ALL_PAGES.slug: ALL_PAGES,
    REDIRECTS.slug: REDIRECTS,
    DOUBLE_REDIRECTS.slug: DOUBLE_REDIRECTS,
    PROTECTED_PAGES.slug: PROTECTED_PAGES,
    PROTECTED_TITLES.slug: PROTECTED_TITLES,
    PROTECTION_LOG.slug: PROTECTION_LOG,
    SHORT_PAGES.slug: SHORT_PAGES,
    LONG_PAGES.slug: LONG_PAGES,
    MOST_REVISIONS.slug: MOST_REVISIONS,
    MOST_CATEGORIES.slug: MOST_CATEGORIES,
    UNCATEGORIZED_PAGES.slug: UNCATEGORIZED_PAGES,
    PREFIX_INDEX.slug: PREFIX_INDEX,
    ANCIENT_PAGES.slug: ANCIENT_PAGES,
    FEWEST_REVISIONS.slug: FEWEST_REVISIONS,
    DEADEND_PAGES.slug: DEADEND_PAGES,
    PAGES_WITH_PROP.slug: PAGES_WITH_PROP,
    UNPATROLLED_PAGES.slug: UNPATROLLED_PAGES,
    CATEGORIES.slug: CATEGORIES,
}
"""Listings owned by this module, keyed by route slug."""
