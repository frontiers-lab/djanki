"""Email page watchers when a revision is created.

The sweep is command-line driven (cron style). It reads ``revision.created``
outbox events in insertion order and sends one plain-text message per eligible
watcher. The outbox rows are deliberately left undelivered so other consumers keep
receiving them; idempotency comes from :class:`~apps.user.models.WatchlistNotice`,
whose ``(user, revision)`` constraint is checked and written in the same
transaction as the delivery.
"""

from __future__ import annotations

import json
import logging
from typing import Any, TypedDict

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.core.models.outbox import OutboxEvent
from apps.core.models.revision import Revision
from apps.core.namespaces import namespace_name
from apps.core.services.events import REVISION_CREATED
from apps.user.models import UserPreferences, Watch, WatchlistNotice
from apps.user.services.email import email_available, send_watchlist_change_email
from apps.user.services.watchlist import unexpired_watch_q

logger = logging.getLogger(__name__)


class _PreferenceRow(TypedDict):
    """The three preference columns the sweep needs for one watcher."""

    user_id: int
    email_allow: bool
    watchlist_email: bool


def _site_url(path: str) -> str:
    """Prefix ``path`` with ``DJANKI_SITE_URL`` when one is configured."""
    base = str(getattr(settings, "DJANKI_SITE_URL", "") or "").rstrip("/")
    return f"{base}{path}" if base else path


def _full_title(namespace: int, title: str) -> str:
    """Return a URL-friendly ``Namespace:Title`` key with underscores for spaces."""
    name = namespace_name(namespace)
    value = title.replace(" ", "_")
    return f"{name}:{value}" if name else value


def _page_url(namespace: int, title: str) -> str:
    """Return an absolute URL for the page, or the page-info fallback."""
    if not title:
        return _site_url(reverse("wiki-special-page-info"))
    return _site_url(reverse("wiki-page", kwargs={"title": _full_title(namespace, title)}))


def _revision_url(revision: Revision) -> str:
    """Return an absolute permalink URL for ``revision``."""
    return _site_url(reverse("wiki-revision", kwargs={"lookup": revision.pk}))


def _event_data(event: OutboxEvent) -> dict[str, Any] | None:
    """Parse an outbox event's canonical JSON payload, or ``None`` when invalid."""
    try:
        data = json.loads(event.payload)
    except (TypeError, ValueError):
        logger.warning("Skipping outbox event %s with an invalid payload", event.event_id)
        return None
    return data if isinstance(data, dict) else None


def _preferences_by_user(user_ids: list[int]) -> dict[int, _PreferenceRow]:
    """Return ``user_id -> {email_allow, watchlist_email}`` for existing rows."""
    return {
        row["user_id"]: row
        for row in UserPreferences.objects.filter(user_id__in=user_ids).values(
            "user_id", "email_allow", "watchlist_email"
        )
    }


def notify_watchlist_changes(*, limit: int | None = None) -> dict[str, int]:
    """Send pending watchlist-change notices and return sent/skipped/failed counts.

    ``revision.created`` events are read oldest first; ``limit`` caps how many
    events one pass examines (``None`` examines the whole log). The event rows are
    not consumed. ``skipped`` counts watchers who were not eligible (inactive,
    deleted, unconfirmed, missing either email opt-in) or already notified for this
    revision. ``failed`` counts delivery errors, which are logged and leave no
    notice row so a later run retries them.

    Deleted or suppressed pages and suppressed revisions are ignored entirely so no
    title, editor or summary leaks by email.
    """
    counts = {"sent": 0, "skipped": 0, "failed": 0}
    mail_enabled = email_available()
    events = OutboxEvent.objects.filter(event_type=REVISION_CREATED).order_by("id")
    if limit is not None:
        events = events[: max(0, limit)]

    for event in events:
        data = _event_data(event)
        if data is None:
            continue
        revision_id = data.get("revision_id")
        if not isinstance(revision_id, int):
            continue
        revision = Revision.objects.select_related("page", "author").filter(pk=revision_id).first()
        if revision is None:
            continue
        page = revision.page
        if page.is_deleted or page.is_suppressed or revision.suppressed or revision.deleted:
            continue

        watchers = (
            Watch.objects.filter(page=page).filter(unexpired_watch_q()).select_related("user")
        )
        if revision.author_id is not None:
            watchers = watchers.exclude(user_id=revision.author_id)
        watcher_rows = list(watchers)
        if not watcher_rows:
            continue

        user_ids = [watch.user_id for watch in watcher_rows]
        preferences = _preferences_by_user(user_ids)
        already_notified = set(
            WatchlistNotice.objects.filter(
                revision_id=revision_id,
                user_id__in=user_ids,
            ).values_list("user_id", flat=True)
        )

        title = str(data.get("title") or page.primary_title or f"Page {page.pk}")
        namespace = data.get("namespace")
        namespace_id = namespace if isinstance(namespace, int) else page.namespace
        page_url = _page_url(namespace_id, title)
        revision_url = _revision_url(revision)
        editor = str(data.get("actor") or revision.author_name or "Someone")
        comment = str(data.get("comment") or revision.comment or "")
        minor = bool(data.get("minor"))
        bot = bool(data.get("bot"))

        for watch in watcher_rows:
            watcher = watch.user
            preference = preferences.get(watcher.pk)
            eligible = (
                watcher.is_active
                and not watcher.is_deleted
                and bool(watcher.email)
                and watcher.email_confirmed_at is not None
                and preference is not None
                and bool(preference["email_allow"])
                and bool(preference["watchlist_email"])
            )
            if not eligible or not mail_enabled:
                counts["skipped"] += 1
                continue
            if watcher.pk in already_notified:
                counts["skipped"] += 1
                continue
            try:
                with transaction.atomic():
                    _notice, created = WatchlistNotice.objects.get_or_create(
                        user=watcher,
                        revision=revision,
                        defaults={"page": page, "sent_at": timezone.now()},
                    )
                    if not created:
                        counts["skipped"] += 1
                        continue
                    send_watchlist_change_email(
                        user=watcher,
                        page_title=title,
                        editor=editor,
                        comment=comment,
                        revision_url=revision_url,
                        page_url=page_url,
                        minor=minor,
                        bot=bot,
                    )
            except IntegrityError:
                logger.debug(
                    "Watchlist notice already recorded for revision %s and user %s",
                    revision_id,
                    watcher.pk,
                )
                counts["skipped"] += 1
                continue
            except Exception:  # noqa: BLE001 - one delivery failure must not stop the sweep
                logger.exception(
                    "Failed to send watchlist notice for revision %s to user %s",
                    revision_id,
                    watcher.pk,
                )
                counts["failed"] += 1
                continue
            # The notice row commits only when the send above succeeded.
            counts["sent"] += 1

    return counts


__all__ = ["notify_watchlist_changes"]
