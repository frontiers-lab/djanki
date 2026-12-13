"""Read-only query helpers used by the API and admin."""

from __future__ import annotations

from typing import Any

from django.db.models import (
    Count,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.functions import Coalesce

from apps.core.constants import SlotRole
from apps.core.exceptions import PageNotFound
from apps.core.models.page import Page
from apps.core.models.slot import RevisionSlot
from apps.core.models.tag import RevisionTag
from apps.core.models.title_binding import TitleBinding
from apps.core.permissions import can, can_review_suppressed


def public_tag_usage_count() -> Count:
    """Return a ``Count`` over publicly visible revision tag applications.

    Tag usage counts are exposed to ordinary readers, so deleted pages/revisions and
    suppressed revisions must not inflate them: the count is the size of the same
    public application set that ``TagRevisionsView`` shows to an unprivileged caller.
    """
    return Count(
        "revisions",
        filter=Q(
            revisions__revision__deleted=False,
            revisions__revision__suppressed=False,
            revisions__revision__page__is_deleted=False,
            revisions__revision__page__is_suppressed=False,
        ),
    )


def active_primary_bindings_prefetch(lookup: str = "title_bindings") -> Prefetch:
    """Return a Prefetch that feeds ``Page.active_primary_bindings``.

    ``lookup`` is the relation path from the model being prefetched —
    ``"title_bindings"`` on Page querysets, ``"page__title_bindings"`` when the
    queryset starts at another model. With this applied, ``Page.primary_title`` and
    ``canonical_title_key`` resolve from the prefetch cache instead of issuing a
    query per page.
    """
    return Prefetch(
        lookup,
        queryset=TitleBinding.objects.filter(is_primary=True, released_at__isnull=True),
        to_attr="active_primary_bindings",
    )


def revision_tags_prefetch(lookup: str = "revision_tags") -> Prefetch:
    """Return a one-query Prefetch for revision tags with their registry rows.

    ``prefetch_related("revision_tags__tag")`` costs two queries; selecting the
    registry row in the same query halves it while keeping ``.all()`` backed by the
    prefetch cache. ``lookup`` accepts a nested path such as
    ``"current_revision__revision_tags"``.
    """
    return Prefetch(lookup, queryset=RevisionTag.objects.select_related("tag"))


def annotate_byte_change(queryset: QuerySet[Any]) -> QuerySet[Any]:
    """Annotate a revision queryset with main-slot size and parent delta.

    ``main_size`` is the revision's stored main-slot byte size; ``parent_size``
    is the parent revision's main-slot size (zero when the parent is absent, so
    a first revision's delta is its full size). ``byte_change`` is the signed
    difference between them. The two correlated subqueries keep the listing at
    one query regardless of the number of rows.
    """
    main_size = Subquery(
        RevisionSlot.objects.filter(
            revision=OuterRef("pk"),
            role=SlotRole.MAIN,
        ).values(
            "content__size"
        )[:1],
        output_field=IntegerField(),
    )
    parent_size = Subquery(
        RevisionSlot.objects.filter(
            revision_id=OuterRef("parent_revision_id"),
            role=SlotRole.MAIN,
        ).values("content__size")[:1],
        output_field=IntegerField(),
    )
    return queryset.annotate(main_size=main_size, parent_size=parent_size).annotate(
        byte_change=ExpressionWrapper(
            Coalesce(F("main_size"), Value(0), output_field=IntegerField())
            - Coalesce(F("parent_size"), Value(0), output_field=IntegerField()),
            output_field=IntegerField(),
        )
    )


def watcher_count(page: Page) -> int:
    """Return the number of unexpired watchers for ``page`` (count only).

    Expired ``Watch`` rows are kept so a later watch can reuse them; they do not
    count here. The caller must already have established read access to the
    page: this helper deliberately never exposes watcher identities.
    """
    from apps.user.services.watchlist import unexpired_watch_q

    return page.watches.filter(unexpired_watch_q()).count()


def get_page_for_read(page_id: int) -> Page:
    """Return a page with the relations needed for rendering."""
    try:
        return Page.objects.select_related("current_revision", "redirect_target").get(pk=page_id)
    except Page.DoesNotExist as exc:
        raise PageNotFound(details={"page_id": page_id}) from exc


def visible_pages(user, *, include_deleted: bool = False) -> QuerySet[Page]:
    """Return the page-list queryset filtered by ``user``'s visibility rights.

    Deleted pages are only listed when explicitly requested; suppressed pages are
    hidden from callers lacking the delete/suppress review rights.
    """
    if not can(user, "read"):
        return Page.objects.none()
    queryset = Page.objects.order_by("-updated_at").filter(is_deleted=include_deleted)
    if not can_review_suppressed(user):
        queryset = queryset.filter(is_suppressed=False)
        queryset = queryset.filter(
            Q(current_revision__isnull=True) | Q(current_revision__suppressed=False)
        )
    return queryset.select_related("current_revision").prefetch_related(
        active_primary_bindings_prefetch()
    )


def page_history(page: Page) -> QuerySet[Any]:
    """Return a page's revision history queryset, newest first (brief rows).

    Callers paginate as they need; the queryset carries only the relations the
    brief serializer renders, including change tags via one prefetch.
    """
    return (
        page.revisions.select_related("author")
        .prefetch_related(revision_tags_prefetch())
        .order_by("-page_rev_number")
    )


def get_active_binding(namespace: int, normalized_title: str) -> TitleBinding | None:
    """Return the active binding for a title, if any."""
    return (
        TitleBinding.objects.select_related("page", "page__redirect_target")
        .filter(
            namespace=namespace,
            normalized_title=normalized_title,
            released_at__isnull=True,
        )
        .first()
    )


def find_deleted_page(raw_title: str, namespace: int = 0) -> TitleBinding | None:
    """Return the newest title-binding history row for a soft-deleted page.

    Deleting a page releases its active title bindings, so ordinary title
    resolution cannot find it. Restoration needs the page id: this lookup walks
    the released binding history for the normalized title and returns the newest
    row whose page is still soft-deleted. It is a read-only helper; callers must
    still run the restore permission check before exposing deleted material.

    Raises:
        InvalidTitle: If ``raw_title`` cannot be normalized.
    """
    from apps.core.titles import normalize_title

    requested = normalize_title(raw_title, namespace)
    return (
        TitleBinding.objects.select_related("page", "page__current_revision")
        .filter(
            namespace=requested.namespace,
            normalized_title=requested.key,
            page__is_deleted=True,
        )
        .order_by("-id")
        .first()
    )


def title_binding_history(
    normalized_title: str,
    *,
    namespace: int = 0,
    hide_suppressed_revisions: bool = True,
):
    """Return all binding intervals for a title, newest first.

    Pages with a suppressed current revision stay hidden unless the caller opts in.
    """
    queryset = TitleBinding.objects.select_related("page", "created_revision").filter(
        namespace=namespace, normalized_title=normalized_title
    )
    if hide_suppressed_revisions:
        queryset = queryset.filter(
            Q(page__current_revision__isnull=True) | Q(page__current_revision__suppressed=False)
        )
    return queryset.order_by("-created_at")
