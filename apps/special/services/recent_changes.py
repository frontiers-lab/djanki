"""Shared recent-changes rows interleaving revisions and operation-log entries.

The web recent-changes page and the MediaWiki ``list=recentchanges`` module read
the same two sources: immutable page revisions and the append-only
:class:`~apps.special.models.OperationLog`. This module turns both into one
frozen :class:`RecentChangeRow` shape, applies the shared visibility rules, and
merges the two newest-first streams with a bounded, deterministic pagination
scheme.

Visibility intentionally reuses :func:`visible_log_operations` (and therefore
``visible_operation_history``) so the delete, block and suppression rules match
the dedicated log pages. The merge never reads past the requested page from
either source: see :func:`merge_recent_changes` for the bound.
"""

from __future__ import annotations

import ipaddress
import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Mapping

from django.conf import settings
from django.db.models import (
    Exists,
    ExpressionWrapper,
    F,
    IntegerField,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.core.constants import SlotRole
from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.models.slot import RevisionSlot
from apps.core.models.title_binding import TitleBinding
from apps.core.namespaces import FILE as FILE_NAMESPACE
from apps.core.namespaces import USER as USER_NAMESPACE
from apps.core.namespaces import namespace_name
from apps.core.permissions import can, can_review_suppressed, can_view_hidden_users
from apps.core.selectors import (
    active_primary_bindings_prefetch,
    revision_tags_prefetch,
    visible_pages,
)
from apps.core.services.tags import revision_tag_names
from apps.core.titles import NormalizedTitle
from apps.special.models import OperationLog
from apps.special.services.operations import (
    EVENT_LOG_TYPES,
    LOG_TYPE_EVENTS,
    visible_log_operations,
)
from apps.user.models import Watch
from apps.user.services.watchlist import unexpired_watch_q

REVISION_KIND = "revision"
LOG_KIND = "log"
"""Kind tags carried by :class:`RecentChangeRow`."""

LOG_ACTION_BY_EVENT: dict[str, str] = {
    "page.deleted": "delete",
    "page.restored": "restore",
    "user.blocked": "block",
    "user.unblocked": "unblock",
    "user.rights_changed": "rights",
    "file.uploaded": "upload",
    "page.moved": "move",
    "file.moved": "move",
    "page.patrolled": "patrol",
}
"""MediaWiki log action names for the events the recent-changes stream exposes."""

MAX_LIMIT = 500
"""Upper bound for one page of merged rows, matching the REST and browser limits."""

GROUPED_PREVIEW_ROWS = 5
"""Rows shown for each page group before the ``details`` disclosure expands it."""

GROUPED_SCAN_LIMIT = 2000
"""Newest merged rows inspected when grouping; keeps grouped pagination bounded."""

BLOCK_EVENTS = LOG_TYPE_EVENTS["block"]
"""Block log events; hidden from callers without the block right."""

DEFAULT_MAX_AGE_DAYS = 90
"""Fallback for ``DJANKI_RC_MAX_AGE_DAYS`` when the setting is absent."""


class InvalidRecentChangesFilter(ValueError):
    """Raised when a recent-changes date or title filter cannot be parsed."""


def recent_changes_max_age_days() -> int:
    """Return the configured upper bound for the ``days`` time window.

    The equivalent of MediaWiki's ``$wgRCMaxAge``: readers cannot ask the browser
    or API for more history than the site retains, and the value never drops below
    one day. A malformed setting falls back to :data:`DEFAULT_MAX_AGE_DAYS`.
    """
    raw = getattr(settings, "DJANKI_RC_MAX_AGE_DAYS", DEFAULT_MAX_AGE_DAYS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_MAX_AGE_DAYS
    return max(1, value)


def parse_recent_changes_timestamp(value: str, *, end_of_day: bool = False) -> datetime | None:
    """Parse an ISO-8601 timestamp or ``YYYY-MM-DD`` date for a recent-changes filter.

    A blank value returns ``None``. A date-only value uses the start of that day in
    the active timezone, or its last microsecond when ``end_of_day`` is set, so an
    inclusive lower or upper bound keeps the whole day. A naive timestamp is
    interpreted in the active timezone.

    Raises:
        InvalidRecentChangesFilter: If ``value`` is neither a timestamp nor a date.
    """
    text = (value or "").strip()
    if not text:
        return None
    parsed = parse_datetime(text)
    if parsed is None:
        day = parse_date(text)
        if day is None:
            raise InvalidRecentChangesFilter("Use an ISO-8601 timestamp or a YYYY-MM-DD date.")
        parsed = datetime.combine(day, time.max if end_of_day else time.min)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _subpage_prefix(normalized: NormalizedTitle) -> str:
    """Return the normalized title prefix that identifies subpages of ``normalized``.

    MediaWiki subpages are slash-delimited, so ``Doc`` matches ``Doc/Child`` and
    ``Doc/Child/Grand`` but never ``Docu`` or ``Doc`` itself. Trailing slashes in the
    input collapse into one boundary.
    """
    return f"{normalized.key.rstrip('/')}/"


def _subpage_bindings(normalized: NormalizedTitle) -> QuerySet[TitleBinding]:
    """Return active primary title bindings whose title is a subpage of ``normalized``."""
    return TitleBinding.objects.filter(
        namespace=normalized.namespace,
        normalized_title__startswith=_subpage_prefix(normalized),
        is_primary=True,
        released_at__isnull=True,
    )


@dataclass(frozen=True)
class RecentChangesFilters:
    """Filters shared by the revision and log sources.

    Revision-only filters (``hide_minor``, ``hide_bots``, ``hide_patrolled``) are
    ignored for log rows; performer filters (``user``, ``hide_anons``,
    ``hide_logged_in``, ``hide_myself``) apply to both. ``hide_log`` removes log
    rows, ``log_type`` narrows them to one dedicated log, and the tag tuples map to
    change tags on revisions and to the operation-log ``details["tags"]`` snapshot
    on log rows. ``until`` is the inclusive upper bound paired with ``since``;
    ``subpage_of`` restricts both sources to active subpages of one title, and
    ``hide_categorization`` drops revisions whose main slot is unchanged (the
    property/category-only approximation described in ADR 0067).
    """

    since: datetime | None = None
    until: datetime | None = None
    namespaces: tuple[int, ...] = ()
    user: str = ""
    required_tags: tuple[str, ...] = ()
    shown_tags: tuple[str, ...] = ()
    hidden_tags: tuple[str, ...] = ()
    hide_minor: bool = False
    hide_bots: bool = False
    hide_anons: bool = False
    hide_logged_in: bool = False
    hide_myself: bool = False
    hide_patrolled: bool = False
    hide_log: bool = False
    hide_categorization: bool = False
    subpage_of: NormalizedTitle | None = None
    log_type: str = ""


@dataclass(frozen=True)
class RecentChangeRow:
    """One revision or log row in the shared recent-changes shape."""

    kind: str
    timestamp: datetime
    namespace: int = 0
    title: str = ""
    page_id: int | None = None
    actor_name: str = ""
    actor_username: str = ""
    actor_is_ip: bool = False
    comment: str = ""
    revision_id: int | None = None
    parent_revision_id: int | None = None
    minor: bool = False
    bot: bool = False
    patrolled: bool = False
    is_new: bool = False
    byte_change: int = 0
    tags: tuple[str, ...] = ()
    is_current: bool = False
    watched: bool = False
    log_id: int | None = None
    event: str = ""
    log_type: str = ""
    log_action: str = ""
    target_type: str = ""
    target_id: int | None = None
    target_title: str = ""
    details: Mapping[str, object] = field(default_factory=dict)

    @property
    def row_id(self) -> int:
        """Return the revision or operation-log primary key."""
        return self.revision_id or self.log_id or 0

    @property
    def sort_key(self) -> tuple[datetime, int, int]:
        """Return the stable newest-first key ``(timestamp, kind, id)``.

        The kind rank places revisions before log rows when the timestamps tie,
        so a sort in reverse order is deterministic on every database.
        """
        return (self.timestamp, 1 if self.kind == REVISION_KIND else 0, self.row_id)

    @property
    def is_log(self) -> bool:
        """Return whether this row came from the operation log."""
        return self.kind == LOG_KIND


@dataclass(frozen=True)
class RecentChangesPagination:
    """Count and page-sizing metadata for a merged recent-changes result."""

    count: int
    per_page: int

    @property
    def num_pages(self) -> int:
        """Return the number of pages, at least one."""
        return max(1, math.ceil(self.count / self.per_page))


@dataclass(frozen=True)
class RecentChangesPage:
    """One page of merged rows with a Django-``Page``-compatible surface.

    Templates use ``count``/``number``/``has_next``/``next_page_number`` and the
    nested ``paginator.num_pages``; the names match ``django.core.paginator.Page``
    so the shared pager partial needs no special case.
    """

    rows: tuple[RecentChangeRow, ...]
    paginator: RecentChangesPagination
    number: int
    per_page: int

    @property
    def has_previous(self) -> bool:
        """Return whether a lower page number exists."""
        return self.number > 1

    @property
    def has_next(self) -> bool:
        """Return whether a higher page number exists."""
        return self.number < self.paginator.num_pages

    @property
    def has_other_pages(self) -> bool:
        """Return whether the result spans more than one page."""
        return self.paginator.num_pages > 1

    @property
    def previous_page_number(self) -> int:
        """Return the previous page number."""
        return self.number - 1

    @property
    def next_page_number(self) -> int:
        """Return the next page number."""
        return self.number + 1


@dataclass(frozen=True)
class RecentChangeGroup:
    """Rows sharing one page or log target, ordered by their newest row.

    ``rows`` is the preview slice shown without interaction; ``remaining`` is the
    rest, rendered inside a ``details`` disclosure. ``count`` covers every scanned
    row in the group, so it can be larger than the preview.
    """

    key: tuple[object, ...]
    title: str
    namespace: int
    page_id: int | None
    target_type: str
    target_id: int | None
    timestamp: datetime
    sort_key: tuple[datetime, int, int]
    count: int
    rows: tuple[RecentChangeRow, ...]
    remaining: tuple[RecentChangeRow, ...]


@dataclass(frozen=True)
class RecentChangesGroupPage:
    """One page of grouped recent changes with a Django-``Page``-like surface.

    Pagination counts groups (``paginator.count``), not rows, while
    ``total_rows`` keeps the number of matching changes for display.
    """

    groups: tuple[RecentChangeGroup, ...]
    paginator: RecentChangesPagination
    number: int
    per_page: int
    total_rows: int
    truncated: bool = False

    @property
    def has_previous(self) -> bool:
        """Return whether a lower page number exists."""
        return self.number > 1

    @property
    def has_next(self) -> bool:
        """Return whether a higher page number exists."""
        return self.number < self.paginator.num_pages

    @property
    def has_other_pages(self) -> bool:
        """Return whether the result spans more than one page."""
        return self.paginator.num_pages > 1

    @property
    def previous_page_number(self) -> int:
        """Return the previous page number."""
        return self.number - 1

    @property
    def next_page_number(self) -> int:
        """Return the next page number."""
        return self.number + 1


def _annotate_byte_change(queryset: QuerySet[Revision]) -> QuerySet[Revision]:
    """Annotate the main-slot size and its delta against the parent revision."""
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


def _revision_queryset(user, filters: RecentChangesFilters) -> QuerySet[Revision]:
    """Return the visible revisions matching ``filters``, newest first ordering."""
    queryset = Revision.objects.filter(
        page_id__in=visible_pages(user).values("pk"),
        deleted=False,
    )
    if filters.since is not None:
        queryset = queryset.filter(created_at__gte=filters.since)
    if filters.until is not None:
        queryset = queryset.filter(created_at__lte=filters.until)
    if filters.subpage_of is not None:
        queryset = queryset.filter(
            page_id__in=_subpage_bindings(filters.subpage_of).values("page_id")
        )
    if not can_review_suppressed(user):
        queryset = queryset.exclude(suppressed=True)
    if filters.namespaces:
        queryset = queryset.filter(page__namespace__in=filters.namespaces)
    if filters.user:
        actor = Q(author__username__iexact=filters.user) | Q(author_name__iexact=filters.user)
        # PostgreSQL compares author_ip as inet, not text. Keep names out of that lookup.
        try:
            address = ipaddress.ip_address(filters.user)
        except ValueError:
            pass
        else:
            if "%" not in filters.user:
                actor |= Q(author_ip=str(address))
        queryset = queryset.filter(actor)
    if filters.required_tags:
        queryset = queryset.filter(revision_tags__tag__name__in=filters.required_tags)
    if filters.shown_tags:
        queryset = queryset.filter(revision_tags__tag__name__in=filters.shown_tags)
    if filters.hidden_tags:
        queryset = queryset.exclude(revision_tags__tag__name__in=filters.hidden_tags)
    if filters.required_tags or filters.shown_tags or filters.hidden_tags:
        queryset = queryset.distinct()
    if filters.hide_minor:
        queryset = queryset.filter(minor=False)
    if filters.hide_bots:
        queryset = queryset.filter(bot=False)
    if filters.hide_anons:
        queryset = queryset.filter(author__isnull=False)
    if filters.hide_logged_in:
        queryset = queryset.filter(author__isnull=True)
    if filters.hide_myself and getattr(user, "is_authenticated", False):
        queryset = queryset.exclude(author=user)
    if filters.hide_patrolled:
        queryset = queryset.filter(patrolled=False)
    if filters.hide_categorization:
        # Property and category edits share one immutable ``properties`` slot and
        # reuse the parent's main ``Content`` row. Comparing main content ids keeps
        # the count and pagination exact without parsing JSON in the database; see
        # ADR 0067 for the acknowledged approximation.
        main_content = Subquery(
            RevisionSlot.objects.filter(
                revision=OuterRef("pk"),
                role=SlotRole.MAIN,
            ).values(
                "content_id"
            )[:1],
            output_field=IntegerField(),
        )
        parent_main_content = Subquery(
            RevisionSlot.objects.filter(
                revision_id=OuterRef("parent_revision_id"),
                role=SlotRole.MAIN,
            ).values("content_id")[:1],
            output_field=IntegerField(),
        )
        queryset = queryset.annotate(
            _rc_main_content_id=main_content,
            _rc_parent_main_content_id=parent_main_content,
        ).exclude(
            parent_revision_id__isnull=False,
            _rc_main_content_id=F("_rc_parent_main_content_id"),
        )
    return queryset.select_related("page", "author")


def revision_rows(
    user,
    filters: RecentChangesFilters,
    *,
    limit: int | None = None,
    with_byte_change: bool = False,
    with_watched: bool = False,
    queryset: QuerySet[Revision] | None = None,
) -> list[RecentChangeRow]:
    """Return newest visible revision rows matching ``filters``.

    ``limit`` caps the number of rows fetched; callers merging both sources pass
    the bound documented on :func:`merge_recent_changes`. ``with_byte_change``
    adds the main-slot delta (two subqueries per row) and ``with_watched`` adds the
    caller's watch annotation; both are opt-in so the MediaWiki adapter keeps its
    lighter shape. ``queryset`` lets a caller reuse an already built filtered
    queryset (the merge counts and then reads the same source without repeating
    permission checks).
    """
    if queryset is None:
        queryset = _revision_queryset(user, filters)
    if with_byte_change:
        queryset = _annotate_byte_change(queryset)
    queryset = queryset.prefetch_related(
        active_primary_bindings_prefetch("page__title_bindings"),
        revision_tags_prefetch(),
    )
    if with_watched and getattr(user, "is_authenticated", False):
        queryset = queryset.annotate(
            watched=Exists(
                Watch.objects.filter(user=user, page_id=OuterRef("page_id")).filter(
                    unexpired_watch_q()
                )
            )
        )
    queryset = queryset.order_by("-created_at", "-pk")
    revisions = list(queryset[:limit] if limit is not None else queryset)
    rows: list[RecentChangeRow] = []
    for revision in revisions:
        page = revision.page
        title = page.primary_title or ""
        author = revision.author
        rows.append(
            RecentChangeRow(
                kind=REVISION_KIND,
                timestamp=revision.created_at,
                namespace=page.namespace,
                title=title or f"Page {page.pk}",
                page_id=page.pk,
                actor_name=revision.author_name
                or (str(revision.author_ip) if revision.author_ip else ""),
                actor_username=author.username if author is not None else "",
                actor_is_ip=bool(revision.author_ip and not revision.author_id),
                comment=revision.comment,
                revision_id=revision.pk,
                parent_revision_id=revision.parent_revision_id,
                minor=revision.minor,
                bot=revision.bot,
                patrolled=revision.patrolled,
                is_new=revision.parent_revision_id is None,
                byte_change=getattr(revision, "byte_change", 0) or 0,
                tags=tuple(revision_tag_names(revision)),
                is_current=revision.pk == page.current_revision_id,
                watched=bool(getattr(revision, "watched", False)),
            )
        )
    return rows


def _log_queryset(user, filters: RecentChangesFilters) -> QuerySet[OperationLog]:
    """Return the visible operation-log rows matching ``filters``.

    Change-tag filters describe revision applications only (the operation log
    stores a tag-name snapshot in ``details`` rather than a relational application
    row), so any tag filter omits log rows instead of guessing at JSON containment.
    """
    if (
        filters.hide_log
        or filters.required_tags
        or filters.shown_tags
        or filters.hidden_tags
        or not can(user, "read")
    ):
        return OperationLog.objects.none()
    log_type = filters.log_type or None
    if log_type is not None and log_type not in LOG_TYPE_EVENTS:
        log_type = None
    queryset = visible_log_operations(user, log_type=log_type, since=filters.since)
    if filters.until is not None:
        queryset = queryset.filter(created_at__lte=filters.until)
    if filters.subpage_of is not None:
        subpage_page_ids = _subpage_bindings(filters.subpage_of).values("page_id")
        queryset = queryset.filter(
            Q(target_type="page", target_id__in=subpage_page_ids)
            | Q(
                target_type="revision",
                target_id__in=Revision.objects.filter(page_id__in=subpage_page_ids).values("pk"),
            )
        )
    if not can(user, "block"):
        queryset = queryset.exclude(event__in=BLOCK_EVENTS)
    if filters.namespaces:
        namespaces = set(filters.namespaces)
        condition = Q(pk__in=[])
        if 0 in namespaces:
            condition |= Q(target_type__in=("ip", "ip_range"))
        if FILE_NAMESPACE in namespaces:
            condition |= Q(target_type="file")
        if USER_NAMESPACE in namespaces:
            condition |= Q(target_type="user")
        condition |= Q(
            target_type="page",
            target_id__in=Page.objects.filter(namespace__in=namespaces).values("pk"),
        )
        condition |= Q(
            target_type="revision",
            target_id__in=Revision.objects.filter(page__namespace__in=namespaces).values("pk"),
        )
        queryset = queryset.filter(condition)
    if filters.user:
        queryset = queryset.filter(
            Q(actor__username__iexact=filters.user) | Q(actor_name__iexact=filters.user)
        )
    if filters.hide_anons:
        queryset = queryset.filter(actor__isnull=False)
    if filters.hide_logged_in:
        queryset = queryset.filter(actor__isnull=True)
    if filters.hide_myself and getattr(user, "is_authenticated", False):
        queryset = queryset.exclude(actor=user)
    return queryset.select_related("actor")


def _looks_like_ip(value: str) -> bool:
    """Return whether ``value`` is an IP address or CIDR range."""
    text = (value or "").strip()
    if not text:
        return False
    try:
        ipaddress.ip_network(text, strict=False)
    except ValueError:
        return False
    return True


def _log_action(entry: OperationLog) -> str:
    """Return the MediaWiki log action for one operation-log entry."""
    if entry.event == "page.patrolled":
        return "patrol" if (entry.details or {}).get("patrolled") else "unpatrol"
    return LOG_ACTION_BY_EVENT.get(entry.event, entry.event)


def _full_title(title: str, namespace: int) -> str:
    """Prefix a display title with its namespace name when the namespace has one."""
    name = namespace_name(namespace)
    if not name or title.casefold().startswith(f"{name}:".casefold()):
        return title
    return f"{name}:{title}"


def _file_title(title: str) -> str:
    """Return a file target with exactly one ``File:`` prefix."""
    return _full_title(title, FILE_NAMESPACE)


def _tag_names(value: object) -> tuple[str, ...]:
    """Return a JSON list value as a tuple of tag names."""
    if isinstance(value, (list, tuple)):
        return tuple(str(item) for item in value)
    return ()


def log_rows(
    user,
    filters: RecentChangesFilters,
    *,
    limit: int | None = None,
    queryset: QuerySet[OperationLog] | None = None,
) -> list[RecentChangeRow]:
    """Return newest visible operation-log rows matching ``filters``.

    Delete/restore rows, deleted or suppressed targets, IP block rows and (for
    callers without ``user.block_user``) every block row are filtered out before
    the limit is applied. Hidden block targets stay ``(hidden)`` unless the caller
    holds ``user.hide_user``. Target namespaces are resolved in two batched
    queries, so a page of mixed log rows stays constant in query count.
    ``queryset`` lets a caller reuse an already built filtered queryset.
    """
    if queryset is None:
        queryset = _log_queryset(user, filters)
    queryset = queryset.order_by("-created_at", "-pk")
    entries = list(queryset[:limit] if limit is not None else queryset)
    page_target_ids = {
        entry.target_id
        for entry in entries
        if entry.target_type == "page" and entry.target_id is not None
    }
    page_namespaces = dict(
        Page.objects.filter(pk__in=page_target_ids).values_list("pk", "namespace")
    )
    revision_target_ids = {
        entry.target_id
        for entry in entries
        if entry.target_type == "revision" and entry.target_id is not None
    }
    revision_pages: dict[int, tuple[int, int]] = {
        pk: (page_id, namespace)
        for pk, page_id, namespace in Revision.objects.filter(
            pk__in=revision_target_ids
        ).values_list("pk", "page_id", "page__namespace")
    }
    can_view_hidden = can_view_hidden_users(user)
    rows: list[RecentChangeRow] = []
    for entry in entries:
        details = entry.details or {}
        stored_title = entry.target_title or ""
        redact = stored_title == "(hidden)" or (
            bool(details.get("hide_user")) and not can_view_hidden
        )
        target_title = "(hidden)" if redact else stored_title
        namespace = 0
        page_id: int | None = None
        title = target_title
        if entry.target_type == "page":
            namespace = page_namespaces.get(entry.target_id or 0, 0)
            page_id = entry.target_id
            title = _full_title(target_title, namespace) if target_title else ""
        elif entry.target_type == "revision":
            resolved = revision_pages.get(entry.target_id or 0)
            if resolved is not None:
                page_id, namespace = resolved
            title = _full_title(target_title, namespace) if target_title else ""
        elif entry.target_type == "file":
            namespace = FILE_NAMESPACE
            title = _file_title(target_title) if target_title else ""
        elif entry.target_type == "user":
            namespace = USER_NAMESPACE
            title = _full_title(target_title, namespace) if target_title else ""
        if redact:
            title = "(hidden)"
        actor = entry.actor
        actor_name = entry.actor_name or ""
        rows.append(
            RecentChangeRow(
                kind=LOG_KIND,
                timestamp=entry.created_at,
                namespace=namespace,
                title=title
                or target_title
                or f"{entry.target_type} {entry.target_id or ''}".strip(),
                page_id=page_id,
                actor_name=actor_name,
                actor_username=actor.username if actor is not None else "",
                actor_is_ip=actor is None and _looks_like_ip(actor_name),
                comment=entry.reason,
                tags=_tag_names(details.get("tags")),
                log_id=entry.pk,
                event=entry.event,
                log_type=EVENT_LOG_TYPES.get(entry.event, ""),
                log_action=_log_action(entry),
                target_type=entry.target_type,
                target_id=entry.target_id,
                target_title=target_title,
                details=details,
            )
        )
    return rows


def _bounded_page(value: int) -> int:
    """Return a page number of at least one."""
    return max(1, int(value))


def merge_recent_changes(
    user,
    filters: RecentChangesFilters,
    limit: int,
    page: int,
    *,
    include_revisions: bool = True,
    include_logs: bool = True,
) -> RecentChangesPage:
    """Merge revision and log rows newest first and return one requested page.

    Page ``p`` (one-based) with ``limit`` rows per page starts at
    ``(p - 1) * limit``. The function fetches at most ``limit * p`` rows from each
    included source and slices the merged list, so the result is exact: a row that
    is not among the first ``limit * p`` rows of its own source cannot be among the
    first ``limit * p`` rows of the union (every row above it in that source would
    also rank above it in the union). Two ``COUNT`` queries supply the total for
    the pager.

    Rows sort by ``(timestamp, kind, id)`` descending, with revisions before log
    rows on an exact timestamp tie. The requested page is clamped to the last
    available page, matching ``Paginator.get_page``.
    """
    per_page = max(1, min(int(limit), MAX_LIMIT))
    requested = _bounded_page(page)
    revision_queryset = _revision_queryset(user, filters) if include_revisions else None
    log_queryset = _log_queryset(user, filters) if include_logs else None
    revision_count = revision_queryset.count() if revision_queryset is not None else 0
    log_count = log_queryset.count() if log_queryset is not None else 0
    pagination = RecentChangesPagination(revision_count + log_count, per_page)
    number = min(requested, pagination.num_pages)
    bound = number * per_page
    merged: list[RecentChangeRow] = []
    if revision_queryset is not None:
        merged.extend(
            revision_rows(
                user,
                filters,
                limit=bound,
                with_byte_change=True,
                with_watched=True,
                queryset=revision_queryset,
            )
        )
    if log_queryset is not None:
        merged.extend(log_rows(user, filters, limit=bound, queryset=log_queryset))
    merged.sort(key=lambda row: row.sort_key, reverse=True)
    start = (number - 1) * per_page
    return RecentChangesPage(
        rows=tuple(merged[start : start + per_page]),
        paginator=pagination,
        number=number,
        per_page=per_page,
    )


def _group_key(row: RecentChangeRow) -> tuple[object, ...]:
    """Return the page or log-target identity a row is grouped under.

    Page-backed rows (revisions and page/revision log targets) group by
    ``page_id`` so an edit and a move of one page share a group. Other targets
    group by their log target id, falling back to namespace and title for IP
    rows, which carry no id.
    """
    if row.page_id is not None:
        return ("page", row.page_id)
    if row.target_id is not None:
        return (row.target_type or row.kind, row.target_id)
    return (row.target_type or row.kind, row.namespace, row.title)


def group_recent_change_rows(
    rows: Iterable[RecentChangeRow],
    *,
    preview: int = GROUPED_PREVIEW_ROWS,
) -> list[RecentChangeGroup]:
    """Group merged rows by page/target and order groups newest first.

    The group order is the order of each group's newest row, using the same
    ``RecentChangeRow.sort_key`` as the flat stream, so grouping never reorders
    time. Within a group rows stay newest first: the first ``preview`` rows are
    the always-visible slice and the rest go into the disclosure.
    """
    preview = max(0, int(preview))
    buckets: dict[tuple[object, ...], list[RecentChangeRow]] = {}
    for row in rows:
        buckets.setdefault(_group_key(row), []).append(row)

    groups: list[RecentChangeGroup] = []
    for key, members in buckets.items():
        members.sort(key=lambda item: item.sort_key, reverse=True)
        newest = members[0]
        groups.append(
            RecentChangeGroup(
                key=key,
                title=newest.title,
                namespace=newest.namespace,
                page_id=newest.page_id,
                target_type=newest.target_type,
                target_id=newest.target_id,
                timestamp=newest.timestamp,
                sort_key=newest.sort_key,
                count=len(members),
                rows=tuple(members[:preview]),
                remaining=tuple(members[preview:]),
            )
        )
    groups.sort(key=lambda group: group.sort_key, reverse=True)
    return groups


def group_recent_changes(
    user,
    filters: RecentChangesFilters,
    groups_per_page: int,
    page: int,
    *,
    include_revisions: bool = True,
    include_logs: bool = True,
    preview: int = GROUPED_PREVIEW_ROWS,
    scan_limit: int = GROUPED_SCAN_LIMIT,
) -> RecentChangesGroupPage:
    """Group the visible merged stream and page over groups, not rows.

    Only the newest ``scan_limit`` merged rows are inspected, which bounds the
    read cost while keeping the group order exact: a group whose newest row is
    below the cut cannot rank above any group seen inside the window. Group
    counts and previews are therefore relative to that newest window;
    ``truncated`` reports when matching rows exist below it. Filters, byte deltas
    and watch annotations come from the same selectors as the flat merge.
    """
    per_page = max(1, min(int(groups_per_page), MAX_LIMIT))
    requested = _bounded_page(page)
    revision_queryset = _revision_queryset(user, filters) if include_revisions else None
    log_queryset = _log_queryset(user, filters) if include_logs else None
    revision_count = revision_queryset.count() if revision_queryset is not None else 0
    log_count = log_queryset.count() if log_queryset is not None else 0
    total_rows = revision_count + log_count

    merged: list[RecentChangeRow] = []
    if revision_queryset is not None:
        merged.extend(
            revision_rows(
                user,
                filters,
                limit=scan_limit,
                with_byte_change=True,
                with_watched=True,
                queryset=revision_queryset,
            )
        )
    if log_queryset is not None:
        merged.extend(log_rows(user, filters, limit=scan_limit, queryset=log_queryset))
    merged.sort(key=lambda row: row.sort_key, reverse=True)
    groups = group_recent_change_rows(merged[:scan_limit], preview=preview)

    pagination = RecentChangesPagination(len(groups), per_page)
    number = min(requested, pagination.num_pages)
    start = (number - 1) * per_page
    return RecentChangesGroupPage(
        groups=tuple(groups[start : start + per_page]),
        paginator=pagination,
        number=number,
        per_page=per_page,
        total_rows=total_rows,
        truncated=total_rows > scan_limit,
    )
