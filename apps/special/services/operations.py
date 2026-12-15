"""Operation-log persistence and query helpers."""

from __future__ import annotations

from datetime import datetime

from django.db.models import Q, QuerySet

from apps.core.models.page import Page
from apps.core.models.revision import Revision
from apps.core.permissions import can, can_review_suppressed, can_view_deleted
from apps.file.models import File
from apps.special.models import OperationLog
from common.utils import actor_name

DELETE_EVENTS = frozenset(
    {
        "page.deleted",
        "page.restored",
        "file.deleted",
        "file.restored",
        "revision.suppressed",
        "revision.unsuppressed",
    }
)
"""Operation events that reveal deleted content and require the review right."""

LOG_TYPE_EVENTS: dict[str, frozenset[str]] = {
    "delete": DELETE_EVENTS,
    "block": frozenset({"user.blocked", "user.unblocked"}),
    "rights": frozenset({"user.rights_changed"}),
    "upload": frozenset({"file.uploaded"}),
    "move": frozenset({"page.moved", "file.moved"}),
    "patrol": frozenset({"page.patrolled"}),
}
"""MediaWiki log types exposed as dedicated pages, mapped to their events."""

EVENT_LOG_TYPES: dict[str, str] = {
    event: log_type for log_type, events in LOG_TYPE_EVENTS.items() for event in events
}
"""Reverse map from one operation event to its dedicated log type."""


def record_operation(
    *,
    event: str,
    target_type: str,
    target_id: int | None,
    actor,
    target_title: str = "",
    reason: str = "",
    details: dict[str, object] | None = None,
) -> None:
    """Persist one operation event from the core hook registry."""
    OperationLog.objects.create(
        event=event,
        target_type=target_type,
        target_id=target_id,
        target_title=target_title,
        actor=actor,
        actor_name=actor_name(actor),
        reason=reason,
        details=details or {},
    )


def operation_history(
    *,
    target_type: str | None = None,
    target_id: int | None = None,
    event: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> QuerySet[OperationLog]:
    """Return newest operations, optionally filtered by target, event and time."""
    queryset = OperationLog.objects.select_related("actor").order_by("-created_at", "-pk")
    if target_type:
        queryset = queryset.filter(target_type=target_type)
    if target_id is not None:
        queryset = queryset.filter(target_id=target_id)
    if event:
        queryset = queryset.filter(event=event)
    if since is not None:
        queryset = queryset.filter(created_at__gte=since)
    if until is not None:
        queryset = queryset.filter(created_at__lte=until)
    return queryset


def visible_operation_history(user, **filters) -> QuerySet[OperationLog]:
    """Return history with delete/restore events hidden from unauthorized callers."""
    queryset = operation_history(**filters)
    if not can_view_deleted(user):
        queryset = queryset.exclude(event__in=DELETE_EVENTS)
    return queryset


def visible_log_operations(
    user, *, log_type: str | None = None, since: datetime | None = None
) -> QuerySet[OperationLog]:
    """Return visible operation rows for every log type or one dedicated type.

    The delete log reuses ``visible_operation_history`` so delete/restore rows stay
    hidden from callers without the deleted-content right. Every log additionally
    hides page, revision and file targets that the caller may not see: suppressed
    rows stay hidden from callers without the suppression right, and deleted rows
    stay hidden from callers without the deleted-content right. Block rows that
    target an IP or range are hidden from callers without ``user.block_user``.

    Args:
        user: The requesting user.
        log_type: A registered dedicated log type, or ``None`` for every type.
        since: Optional lower bound for ``created_at``.

    Raises:
        KeyError: If ``log_type`` is given and is not a registered log type.
    """
    events: set[str] | frozenset[str]
    if log_type is None:
        events = {event for group in LOG_TYPE_EVENTS.values() for event in group}
    else:
        events = LOG_TYPE_EVENTS[log_type]
    queryset = visible_operation_history(user, since=since).filter(event__in=events)
    if not can_review_suppressed(user):
        queryset = queryset.exclude(
            target_type="page",
            target_id__in=Page.objects.filter(is_suppressed=True).values("pk"),
        )
        queryset = queryset.exclude(
            target_type="revision",
            target_id__in=Revision.objects.filter(
                Q(suppressed=True) | Q(page__is_suppressed=True)
            ).values("pk"),
        )
    if not can_view_deleted(user):
        queryset = queryset.exclude(
            target_type="page",
            target_id__in=Page.objects.filter(is_deleted=True).values("pk"),
        )
        queryset = queryset.exclude(
            target_type="revision",
            target_id__in=Revision.objects.filter(
                Q(deleted=True) | Q(page__is_deleted=True)
            ).values("pk"),
        )
        queryset = queryset.exclude(
            target_type="file",
            target_id__in=File.objects.filter(is_deleted=True).values("pk"),
        )
    if not can(user, "block"):
        queryset = queryset.exclude(target_type__in=("ip", "ip_range"))
    return queryset


def visible_log_history(
    user, *, log_type: str, since: datetime | None = None
) -> QuerySet[OperationLog]:
    """Return one dedicated log type with deleted and suppressed targets hidden.

    Thin compatibility wrapper over :func:`visible_log_operations` for the
    dedicated ``Special:Log/<type>`` pages and the MediaWiki ``logevents`` module.

    Raises:
        KeyError: If ``log_type`` is not a registered dedicated log type.
    """
    return visible_log_operations(user, log_type=log_type, since=since)
