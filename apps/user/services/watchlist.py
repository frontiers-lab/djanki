"""Watchlist services.

A ``Watch`` row may carry an ``expires_at``; ``None`` means it never expires.
Expired rows are deliberately kept so a later watch reuses the same ``(user,
page)`` row, but every read path (listing, notifications, recent-change
emphasis and ``is_watching``) treats them as absent.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TypedDict

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.exceptions import InvalidTitle
from apps.core.models.page import Page
from apps.core.models.title_binding import TitleBinding
from apps.core.permissions import can
from apps.core.selectors import visible_pages
from apps.core.titles import normalize_title
from apps.user.exceptions import InvalidWatchExpiry, WatchNotFound
from apps.user.models import Watch


def unexpired_watch_q(*, prefix: str = "", now: datetime | None = None) -> Q:
    """Return a ``Q`` matching watch rows that have not expired.

    ``prefix`` is the ORM lookup prefix of the watch relation (for example
    ``"watches__"`` when filtering pages). The bound is evaluated once so every
    condition in one query uses the same instant.
    """
    moment = now or timezone.now()
    return Q(**{f"{prefix}expires_at__isnull": True}) | Q(**{f"{prefix}expires_at__gt": moment})


def watch_page(*, user, page: Page, expires_at: datetime | None = None) -> bool:
    """Add ``page`` to ``user``'s watchlist and return whether it was newly added.

    ``expires_at=None`` means the watch never expires. An existing row (including
    an expired one) is reactivated by updating its expiry instead of inserting a
    duplicate, so the return value is ``True`` only when the row did not exist.
    """
    with transaction.atomic():
        watch, created = Watch.objects.get_or_create(
            user=user,
            page=page,
            defaults={"expires_at": expires_at},
        )
        if not created and watch.expires_at != expires_at:
            watch.expires_at = expires_at
            watch.save(update_fields=["expires_at"])
    return created


def unwatch_page(*, user, page: Page) -> bool:
    """Remove a page from ``user``'s watchlist; return whether a row was removed."""
    with transaction.atomic():
        removed, _ = Watch.objects.filter(user=user, page=page).delete()
    return removed > 0


def toggle_watch(*, user, page: Page, expires_at: datetime | None = None) -> bool:
    """Toggle ``page`` on ``user``'s watchlist and return the new watching state."""
    if is_watching(user=user, page=page):
        unwatch_page(user=user, page=page)
        return False
    watch_page(user=user, page=page, expires_at=expires_at)
    return True


def is_watching(*, user, page: Page) -> bool:
    """Return whether ``user`` currently watches ``page``.

    An expired row does not count as watching even though it is still stored.
    """
    if not getattr(user, "is_authenticated", False):
        return False
    return Watch.objects.filter(user=user, page=page).filter(unexpired_watch_q()).exists()


def watchlist_pages(user):
    """Return visible pages on ``user``'s watchlist, newest page update first.

    Expired watches are excluded. The watch and expiry conditions live in one
    ``filter()`` call so they constrain the same joined row.
    """
    if not getattr(user, "is_authenticated", False):
        return Page.objects.none()
    active = Q(watches__expires_at__isnull=True) | Q(watches__expires_at__gt=timezone.now())
    return visible_pages(user).filter(Q(watches__user=user) & active).distinct()


def watchlist_entries(user):
    """Return the caller's active ``Watch`` rows for visible pages, newest first."""
    if not getattr(user, "is_authenticated", False):
        return Watch.objects.none()
    visible_ids = visible_pages(user).values("pk")
    return (
        Watch.objects.filter(user=user, page_id__in=visible_ids)
        .filter(unexpired_watch_q())
        .select_related("page")
        .order_by("-created_at", "-pk")
    )


def watch_expiry_for(*, user, page_ids: list[int]) -> dict[int, datetime | None]:
    """Return ``page_id -> expires_at`` for the caller's active watches."""
    if not getattr(user, "is_authenticated", False) or not page_ids:
        return {}
    rows = (
        Watch.objects.filter(user=user, page_id__in=page_ids)
        .filter(unexpired_watch_q())
        .values_list("page_id", "expires_at")
    )
    return dict(rows)


def set_watchlist_expiry(*, user, page: Page, expires_at: datetime | None) -> bool:
    """Set (or clear, with ``None``) the expiry of an existing watch.

    Raises:
        WatchNotFound: If ``user`` has no watch row for ``page``.
        InvalidWatchExpiry: If the timestamp is in the past.
    """
    if expires_at is not None and expires_at <= timezone.now():
        raise InvalidWatchExpiry("Watch expiry must be in the future")
    with transaction.atomic():
        updated = Watch.objects.filter(user=user, page=page).update(expires_at=expires_at)
    if not updated:
        raise WatchNotFound(details={"page_id": page.pk})
    return True


def renew_watchlist(*, user, page: Page, days: int) -> datetime:
    """Extend an existing watch to ``days`` from now and return the new expiry.

    Raises:
        InvalidWatchExpiry: If ``days`` is not positive.
        WatchNotFound: If ``user`` has no watch row for ``page``.
    """
    if days <= 0:
        raise InvalidWatchExpiry("Renewal days must be positive")
    expires_at = timezone.now() + timedelta(days=days)
    set_watchlist_expiry(user=user, page=page, expires_at=expires_at)
    return expires_at


def clear_watchlist(user) -> int:
    """Delete every watch row for ``user`` and return how many were removed."""
    with transaction.atomic():
        removed, _ = Watch.objects.filter(user=user).delete()
    return removed


class RawWatchlistResult(TypedDict):
    """Per-title outcome of :func:`edit_raw_watchlist`."""

    added: list[str]
    removed: list[str]
    unchanged: list[str]
    invalid: list[dict[str, str]]


def edit_raw_watchlist(*, user, titles: list[str], remove: bool = False) -> RawWatchlistResult:
    """Add or remove several titles in one atomic raw-watchlist edit.

    Each line is normalized and resolved through the active title bindings;
    blank lines are ignored. Per-title failures (invalid, missing or unreadable
    titles) are reported instead of aborting the whole batch, while all
    successful writes commit together.

    Returns a mapping with ``added``, ``removed``, ``unchanged`` (full titles)
    and ``invalid`` (``{"title": raw, "reason": message}`` entries).
    """
    result: RawWatchlistResult = {
        "added": [],
        "removed": [],
        "unchanged": [],
        "invalid": [],
    }
    seen: set[tuple[int, str]] = set()
    with transaction.atomic():
        for raw in titles:
            line = raw.strip()
            if not line:
                continue
            try:
                normalized = normalize_title(line)
            except InvalidTitle as exc:
                result["invalid"].append({"title": line, "reason": exc.message})
                continue
            identity = (normalized.namespace, normalized.key)
            if identity in seen:
                continue
            seen.add(identity)
            binding = (
                TitleBinding.objects.select_related("page")
                .filter(
                    namespace=normalized.namespace,
                    normalized_title=normalized.key,
                    released_at__isnull=True,
                )
                .first()
            )
            if binding is None or binding.page.is_deleted:
                result["invalid"].append({"title": normalized.full_title, "reason": "No such page"})
                continue
            page = binding.page
            if not can(user, "read", page):
                result["invalid"].append(
                    {"title": normalized.full_title, "reason": "You cannot read that page"}
                )
                continue
            if remove:
                removed, _ = Watch.objects.filter(user=user, page=page).delete()
                if removed:
                    result["removed"].append(normalized.full_title)
                else:
                    result["unchanged"].append(normalized.full_title)
            else:
                _watch, created = Watch.objects.get_or_create(
                    user=user,
                    page=page,
                    defaults={"expires_at": None},
                )
                if created:
                    result["added"].append(normalized.full_title)
                else:
                    result["unchanged"].append(normalized.full_title)
    return result


__all__ = [
    "RawWatchlistResult",
    "clear_watchlist",
    "edit_raw_watchlist",
    "is_watching",
    "renew_watchlist",
    "set_watchlist_expiry",
    "toggle_watch",
    "unexpired_watch_q",
    "unwatch_page",
    "watch_expiry_for",
    "watch_page",
    "watchlist_entries",
    "watchlist_pages",
]
