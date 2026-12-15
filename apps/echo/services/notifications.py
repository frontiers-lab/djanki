"""In-app notification creation, read state and per-user delivery preferences."""

from __future__ import annotations

import logging
from typing import Any

from django.db import IntegrityError
from django.utils import timezone

from apps.core.selectors import active_primary_bindings_prefetch
from apps.echo.models import Notification, NotificationPreference, NotificationType
from apps.user.models import Watch
from apps.user.services.watchlist import unexpired_watch_q

logger = logging.getLogger(__name__)

WATCH_NOTIFICATION_LIMIT = 200
"""Maximum watchers notified for one revision in one transaction.

The cap bounds the write amplification of a popular page. Watchers beyond the
limit keep the watch row and see the change in the watchlist and recent changes;
only the in-app fan-out is capped.
"""


def notifications_enabled(user) -> bool:
    """Return whether ``user`` accepts in-app notifications.

    Anonymous, inactive and soft-deleted accounts never receive them. A missing
    preference row means the model default, which is enabled.
    """
    if not getattr(user, "is_authenticated", False):
        return False
    if not getattr(user, "is_active", True) or getattr(user, "is_deleted", False):
        return False
    preference = NotificationPreference.objects.filter(user=user).only("in_app").first()
    return preference.in_app if preference is not None else True


def get_notification_preference(user) -> NotificationPreference:
    """Return ``user``'s preference row, creating it with defaults when absent."""
    preference, _ = NotificationPreference.objects.get_or_create(user=user)
    return preference


def update_notification_preference(user, *, in_app: bool) -> NotificationPreference:
    """Persist the in-app delivery switch for ``user``."""
    preference, _ = NotificationPreference.objects.update_or_create(
        user=user,
        defaults={"in_app": bool(in_app)},
    )
    return preference


def create_notification(
    *,
    recipient,
    notification_type: str,
    title: str,
    body: str = "",
    target_page=None,
    target_page_title: str = "",
    target_revision=None,
    actor=None,
    actor_name: str = "",
    dedupe_key: str = "",
    extra: dict[str, Any] | None = None,
) -> Notification | None:
    """Create one notification, or return ``None`` when it is suppressed.

    Nothing is written for an inactive/deleted recipient, a self-notification, a
    recipient who turned in-app delivery off, or an event whose ``dedupe_key``
    already exists for the same recipient. The unique constraint makes concurrent
    writers cooperate; the loser observes the existing row and returns ``None``.
    """
    if recipient is None or not getattr(recipient, "pk", None):
        return None
    if actor is not None and getattr(actor, "pk", None) == recipient.pk:
        return None
    if not notifications_enabled(recipient):
        return None

    values: dict[str, Any] = {
        "notification_type": notification_type,
        "title": title[:255],
        "body": body,
        "target_page": target_page,
        "target_page_title": target_page_title[:255],
        "target_revision": target_revision,
        "actor": actor if getattr(actor, "pk", None) else None,
        "actor_name": actor_name[:150],
        "extra": extra or {},
    }
    if not dedupe_key:
        return Notification.objects.create(recipient=recipient, **values)

    try:
        notification, created = Notification.objects.get_or_create(
            recipient=recipient,
            dedupe_key=dedupe_key,
            defaults=values,
        )
    except IntegrityError:
        return None
    return notification if created else None


def notify_watched_revision(*, page, revision, actor) -> int:
    """Create one notification per eligible watcher of ``page``.

    The author, inactive and soft-deleted accounts, watchers who disabled in-app
    delivery, and anyone already notified for this revision are skipped. Deleted
    or suppressed pages and revisions produce nothing at all, so titles, editor
    names and summaries cannot leak. Returns the number of rows created.

    Callers run inside the revision transaction. The fan-out is bounded by
    :data:`WATCH_NOTIFICATION_LIMIT` and uses one bulk insert, so a page with many
    watchers does not turn into one query per watcher.
    """
    if page is None or revision is None:
        return 0
    if page.is_deleted or page.is_suppressed or revision.deleted or revision.suppressed:
        return 0

    actor_id = getattr(actor, "pk", None)
    watchers = (
        Watch.objects.filter(page=page)
        .filter(unexpired_watch_q())
        .select_related("user")
        .order_by("user_id")
    )
    if actor_id is not None:
        watchers = watchers.exclude(user_id=actor_id)
    watcher_rows = list(watchers[: WATCH_NOTIFICATION_LIMIT + 1])
    if not watcher_rows:
        return 0
    if len(watcher_rows) > WATCH_NOTIFICATION_LIMIT:
        logger.warning(
            "Notifying only the first %s watchers of page %s",
            WATCH_NOTIFICATION_LIMIT,
            page.pk,
        )
        watcher_rows = watcher_rows[:WATCH_NOTIFICATION_LIMIT]

    recipients = [
        watch.user
        for watch in watcher_rows
        if getattr(watch.user, "is_active", True) and not getattr(watch.user, "is_deleted", False)
    ]
    if not recipients:
        return 0
    recipient_ids = [user.pk for user in recipients]
    disabled = set(
        NotificationPreference.objects.filter(
            user_id__in=recipient_ids,
            in_app=False,
        ).values_list("user_id", flat=True)
    )
    recipients = [user for user in recipients if user.pk not in disabled]
    if not recipients:
        return 0

    dedupe_key = f"watch:{revision.pk}"
    already_notified = set(
        Notification.objects.filter(
            recipient_id__in=[user.pk for user in recipients],
            dedupe_key=dedupe_key,
        ).values_list("recipient_id", flat=True)
    )
    title = page.primary_title or f"Page {page.pk}"
    editor = revision.author_name or "Someone"
    notification_title = f"{editor} edited {title}"
    body = revision.comment or ""
    rows = [
        Notification(
            recipient=user,
            notification_type=NotificationType.WATCH,
            title=notification_title[:255],
            body=body,
            target_page=page,
            target_page_title=title[:255],
            target_revision=revision,
            actor=revision.author if revision.author_id else None,
            actor_name=editor[:150],
            dedupe_key=dedupe_key,
            extra={"page_rev_number": revision.page_rev_number},
        )
        for user in recipients
        if user.pk not in already_notified
    ]
    if not rows:
        return 0
    Notification.objects.bulk_create(rows, ignore_conflicts=True)
    return len(rows)


def notifications_for(user, *, unread_only: bool = False, notification_type: str = ""):
    """Return ``user``'s notifications newest first, optionally filtered."""
    queryset = (
        Notification.objects.filter(recipient=user)
        .select_related("actor", "target_page", "target_revision")
        .prefetch_related(active_primary_bindings_prefetch("target_page__title_bindings"))
    )
    if unread_only:
        queryset = queryset.filter(read_at__isnull=True)
    if notification_type:
        queryset = queryset.filter(notification_type=notification_type)
    return queryset.order_by("-created_at", "-pk")


def unread_notification_count(user) -> int:
    """Return the number of unread notifications for ``user``."""
    if not getattr(user, "is_authenticated", False):
        return 0
    return Notification.objects.filter(recipient=user, read_at__isnull=True).count()


def mark_read(user, notification_id: int) -> bool:
    """Mark one of ``user``'s notifications read; return whether a row changed."""
    updated = Notification.objects.filter(
        pk=notification_id,
        recipient=user,
        read_at__isnull=True,
    ).update(read_at=timezone.now())
    return updated > 0


def mark_all_read(user) -> int:
    """Mark every unread notification for ``user`` read and return the count."""
    return Notification.objects.filter(recipient=user, read_at__isnull=True).update(
        read_at=timezone.now()
    )
