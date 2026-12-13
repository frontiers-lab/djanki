"""Contribution filters shared by the web UI, REST API and MediaWiki adapter.

A contribution is an ordinary :class:`~apps.core.models.revision.Revision`
selected for one author or IP. The browser page, `/api/v1/users/{id}/contributions/`
and MediaWiki `list=usercontribs` all apply the same page-visibility,
deleted-content, namespace, time-window, tag, minor and top-revision rules here,
so the three surfaces cannot drift apart.

Deleted contributions are readable only by callers holding the deleted-content
review right (``core.delete_page`` or ``core.suppress_page``); everyone else gets
an empty queryset rather than a hint that deleted rows exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from django.db.models import F, Q, QuerySet
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.core.models.revision import Revision
from apps.core.permissions import can_review_suppressed, can_view_deleted
from apps.core.selectors import visible_pages


@dataclass(frozen=True)
class ContributionFilters:
    """Parsed filter values for one contribution listing.

    ``start`` and ``end`` are inclusive aware datetimes. ``deleted`` selects
    only revision-deleted rows or rows on soft-deleted pages; it never mixes
    them with ordinary edits.
    """

    namespace: int | None = None
    tag: str = ""
    hide_minor: bool = False
    minor_only: bool = False
    top_only: bool = False
    deleted: bool = False
    start: datetime | None = None
    end: datetime | None = None


def parse_contribution_bound(raw: str, *, end_of_day: bool = False) -> datetime | None:
    """Parse an ISO-8601 date or timestamp into an aware datetime.

    A date-only start means the beginning of that day and a date-only end means
    the last microsecond of it, so a range such as ``start=2026-01-01`` and
    ``end=2026-01-31`` is inclusive. Naive values are interpreted in the
    current timezone.

    Raises:
        ValueError: If ``raw`` is neither a date nor a timestamp.
    """
    value = (raw or "").strip()
    if not value:
        return None
    parsed_date = parse_date(value)
    if parsed_date is not None:
        moment = datetime.combine(parsed_date, time.max if end_of_day else time.min)
    else:
        parsed_datetime = parse_datetime(value)
        if parsed_datetime is None:
            raise ValueError("Use an ISO-8601 date or timestamp.")
        moment = parsed_datetime
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, timezone.get_current_timezone())
    return moment


def _month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """Return the inclusive aware bounds of one calendar month."""
    start = timezone.make_aware(datetime(year, month, 1))
    if month == 12:
        next_start = timezone.make_aware(datetime(year + 1, 1, 1))
    else:
        next_start = timezone.make_aware(datetime(year, month + 1, 1))
    return start, next_start - timedelta(microseconds=1)


def _year_bounds(year: int) -> tuple[datetime, datetime]:
    """Return the inclusive aware bounds of one calendar year."""
    start = timezone.make_aware(datetime(year, 1, 1))
    end = timezone.make_aware(datetime(year, 12, 31, 23, 59, 59, 999999))
    return start, end


def resolve_contribution_bounds(
    *,
    year: str = "",
    month: str = "",
    start: str = "",
    end: str = "",
) -> tuple[datetime | None, datetime | None]:
    """Resolve an explicit range and/or a year/month filter into bounds.

    ``month`` accepts a plain month number when ``year`` is supplied, or a
    combined ``YYYY-MM`` value (as produced by an HTML month input). Supplying
    both a range and a year/month narrows to their intersection.

    Raises:
        ValueError: If a value is malformed or a month is given without a year.
    """
    start_bound = parse_contribution_bound(start)
    end_bound = parse_contribution_bound(end, end_of_day=True)

    year_raw = (year or "").strip()
    month_raw = (month or "").strip()
    if month_raw and "-" in month_raw:
        parts = month_raw.split("-")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError("Use a year (YYYY) and a month (1-12), or YYYY-MM.")
        year_raw, month_raw = parts[0], parts[1]
    if not year_raw and not month_raw:
        return start_bound, end_bound
    if not year_raw:
        raise ValueError("A month filter needs a year (use YYYY-MM).")

    try:
        year_value = int(year_raw)
    except ValueError as exc:
        raise ValueError("Use a numeric year.") from exc
    if not 1 <= year_value <= 9999:
        raise ValueError("Use a year between 1 and 9999.")

    if month_raw:
        try:
            month_value = int(month_raw)
        except ValueError as exc:
            raise ValueError("Use a numeric month.") from exc
        if not 1 <= month_value <= 12:
            raise ValueError("Use a month between 1 and 12.")
        month_start, month_end = _month_bounds(year_value, month_value)
    else:
        month_start, month_end = _year_bounds(year_value)

    start_bound = max(start_bound, month_start) if start_bound else month_start
    end_bound = min(end_bound, month_end) if end_bound else month_end
    return start_bound, end_bound


def contributions_queryset(
    *,
    viewer,
    author=None,
    author_ip: str | None = None,
    filters: ContributionFilters,
) -> QuerySet[Revision]:
    """Return the contributions matching ``filters`` for one author or IP.

    The queryset is not ordered or paginated; callers add ordering and
    pagination. ``author_ip`` is used only when ``author`` is ``None`` and
    matches anonymous revisions. Deleted contributions are returned only to a
    viewer with the deleted-content review right; a caller without it gets an
    empty queryset. Suppressed revisions stay hidden without the suppress
    right, exactly like every other read path.
    """
    include_deleted_pages = filters.deleted and can_view_deleted(viewer)
    visible_filter = Q(page_id__in=visible_pages(viewer, include_deleted=False).values("pk"))
    if include_deleted_pages:
        # A deleted-contribution listing spans both live pages (revision-deleted
        # rows) and soft-deleted pages, so union the two visibility partitions.
        visible_filter |= Q(page_id__in=visible_pages(viewer, include_deleted=True).values("pk"))
    queryset = Revision.objects.filter(visible_filter)
    if author is not None:
        queryset = queryset.filter(author=author)
    elif author_ip is not None:
        queryset = queryset.filter(author__isnull=True, author_ip=author_ip)

    if filters.deleted:
        if not can_view_deleted(viewer):
            return queryset.none()
        queryset = queryset.filter(Q(deleted=True) | Q(page__is_deleted=True))
    else:
        queryset = queryset.filter(deleted=False)

    if not can_review_suppressed(viewer):
        queryset = queryset.filter(suppressed=False)
    if filters.namespace is not None:
        queryset = queryset.filter(page__namespace=filters.namespace)
    if filters.tag:
        queryset = queryset.filter(revision_tags__tag__name=filters.tag).distinct()
    if filters.hide_minor:
        queryset = queryset.filter(minor=False)
    if filters.minor_only:
        queryset = queryset.filter(minor=True)
    if filters.top_only:
        queryset = queryset.filter(pk=F("page__current_revision_id"))
    if filters.start is not None:
        queryset = queryset.filter(created_at__gte=filters.start)
    if filters.end is not None:
        queryset = queryset.filter(created_at__lte=filters.end)
    return queryset.select_related("page", "author")


__all__ = [
    "ContributionFilters",
    "contributions_queryset",
    "parse_contribution_bound",
    "resolve_contribution_bounds",
]
