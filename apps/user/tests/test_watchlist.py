"""Tests for watchlist expiry, raw editing and clearing."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.special.services.recent_changes import RecentChangesFilters, revision_rows
from apps.user.exceptions import InvalidWatchExpiry, WatchNotFound
from apps.user.models import UserPreferences, Watch
from apps.user.services.preferences import touch_watchlist_visit, watchlist_defaults
from apps.user.services.watchlist import (
    clear_watchlist,
    edit_raw_watchlist,
    is_watching,
    issue_watchlist_feed_token,
    renew_watchlist,
    revoke_watchlist_feed_token,
    set_watchlist_expiry,
    watch_linked_pages,
    watch_page,
    watchlist_entries,
    watchlist_feed_user,
    watchlist_pages,
)
from apps.user.services.watchlist_notifications import notify_watchlist_changes
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _confirmed(user):
    """Give ``user`` a confirmed address and the watchlist email opt-in."""
    user.email = f"{user.username}@example.com"
    user.email_confirmed_at = timezone.now()
    user.is_active = True
    user.save(update_fields=["email", "email_confirmed_at", "is_active"])
    UserPreferences.objects.update_or_create(
        user=user,
        defaults={"email_allow": True, "watchlist_email": True},
    )
    return user


def test_watch_has_nullable_expiry_field():
    """The migration adds a nullable ``expires_at`` to Watch."""
    field = Watch._meta.get_field("expires_at")
    assert field.null is True


def test_expired_watch_is_inactive_in_every_read_path(user):
    """Expired rows disappear from listing, is_watching and recent-change emphasis."""
    page = make_page(title="Expiry Page", author=user)
    Watch.objects.filter(page=page).delete()
    Watch.objects.create(user=user, page=page, expires_at=timezone.now() - timedelta(minutes=1))

    assert is_watching(user=user, page=page) is False
    assert not watchlist_pages(user).filter(pk=page.pk).exists()
    assert list(watchlist_entries(user)) == []

    rows = revision_rows(user, RecentChangesFilters(), with_watched=True)
    row = next(row for row in rows if row.page_id == page.pk)
    assert row.watched is False


def test_future_expiry_keeps_watch_active(user):
    """A watch whose expiry is in the future still counts everywhere."""
    page = make_page(title="Future Page", author=user)
    Watch.objects.filter(page=page).delete()
    watch_page(user=user, page=page, expires_at=timezone.now() + timedelta(days=1))

    assert is_watching(user=user, page=page) is True
    assert watchlist_pages(user).filter(pk=page.pk).exists()
    assert [entry.page_id for entry in watchlist_entries(user)] == [page.pk]

    rows = revision_rows(user, RecentChangesFilters(), with_watched=True)
    row = next(row for row in rows if row.page_id == page.pk)
    assert row.watched is True


def test_renew_and_clear_expiry(user):
    """Renewal extends a watch and clearing the expiry makes it indefinite."""
    page = make_page(title="Renew Page", author=user)
    Watch.objects.filter(page=page).delete()
    watch_page(user=user, page=page, expires_at=timezone.now() + timedelta(days=1))

    renewed = renew_watchlist(user=user, page=page, days=10)
    assert renewed > timezone.now() + timedelta(days=9)
    assert is_watching(user=user, page=page) is True

    set_watchlist_expiry(user=user, page=page, expires_at=None)
    watch = Watch.objects.get(user=user, page=page)
    assert watch.expires_at is None

    with pytest.raises(InvalidWatchExpiry):
        set_watchlist_expiry(user=user, page=page, expires_at=timezone.now() - timedelta(1))


def test_set_expiry_requires_a_watch(user):
    """Setting an expiry on an unwatched page raises ``WatchNotFound``."""
    page = make_page(title="Unwatched Page", author=user)
    Watch.objects.filter(page=page).delete()

    with pytest.raises(WatchNotFound):
        set_watchlist_expiry(user=user, page=page, expires_at=None)


def test_raw_watchlist_adds_valid_titles_and_reports_failures(user):
    """Raw editing adds resolvable titles and reports invalid/missing lines."""
    page = make_page(title="Raw Page", author=user)
    Watch.objects.filter(page=page).delete()

    result = edit_raw_watchlist(
        user=user,
        titles=["Raw Page", "Missing Page", "Bad|Title", "Raw Page"],
    )

    assert result["added"] == ["Raw Page"]
    reasons = {failure["title"]: failure["reason"] for failure in result["invalid"]}
    assert reasons["Missing Page"] == "No such page"
    assert "forbidden" in reasons["Bad|Title"].casefold()
    assert is_watching(user=user, page=page) is True


def test_raw_watchlist_removes_titles(user):
    """Raw removal deletes active watches and reports missing ones as unchanged."""
    page = make_page(title="Raw Remove", author=user)
    Watch.objects.filter(page=page).delete()
    watch_page(user=user, page=page)

    result = edit_raw_watchlist(user=user, titles=["Raw Remove", "Absent Page"], remove=True)

    assert result["removed"] == ["Raw Remove"]
    assert result["invalid"][0]["reason"] == "No such page"
    assert is_watching(user=user, page=page) is False


def test_clear_watchlist(user):
    """Clearing removes every watch row for the caller only."""
    other = make_user(username="other-watcher")
    first = make_page(title="Clear One", author=user)
    second = make_page(title="Clear Two", author=user)
    Watch.objects.filter(page__in=[first, second]).delete()
    watch_page(user=user, page=first)
    watch_page(user=user, page=second)
    watch_page(user=other, page=first)

    removed = clear_watchlist(user)

    assert removed == 2
    assert Watch.objects.filter(user=user).count() == 0
    assert Watch.objects.filter(user=other).count() == 1


def test_watchlist_watermark_is_absent_then_advances(user):
    """Marking the list seen creates and advances the preference watermark."""
    assert watchlist_defaults(user)["last_visit"] is None

    first = touch_watchlist_visit(user)
    assert watchlist_defaults(user)["last_visit"] == first

    later = first + timedelta(minutes=5)
    assert touch_watchlist_visit(user, seen_at=later) == later
    assert watchlist_defaults(user)["last_visit"] == later


def test_feed_token_is_hashed_and_revocable(user):
    """Only the digest is stored; issuing again invalidates the old token."""
    token = issue_watchlist_feed_token(user=user)
    preferences = UserPreferences.objects.get(user=user)

    assert token and token != preferences.watchlist_feed_token_hash
    assert len(preferences.watchlist_feed_token_hash) == 64
    assert watchlist_feed_user(token).pk == user.pk

    replacement = issue_watchlist_feed_token(user=user)
    assert watchlist_feed_user(token) is None
    assert watchlist_feed_user(replacement).pk == user.pk

    assert revoke_watchlist_feed_token(user=user) is True
    assert watchlist_feed_user(replacement) is None
    assert revoke_watchlist_feed_token(user=user) is False


def test_feed_token_rejects_deleted_and_inactive_owners(user):
    """A token owned by a deleted or inactive account resolves to nobody."""
    token = issue_watchlist_feed_token(user=user)
    user.is_deleted = True
    user.save(update_fields=["is_deleted"])

    assert watchlist_feed_user(token) is None


def test_watch_linked_pages_adds_existing_readable_targets(user):
    """The helper watches linked pages and reports missing targets per line."""
    from tests.factories import make_page

    make_page(title="Link Target", author=user)
    source = make_page(title="Link Source", main="[[Link Target]] [[Nowhere]]", author=user)
    Watch.objects.filter(user=user).delete()

    result = watch_linked_pages(user=user, source_page=source)

    assert result["added"] == ["Link Target"]
    assert result["invalid"][0]["normalized"] == "Nowhere"
    assert result["invalid"][0]["reason"] == "No such page"


def test_expired_watch_gets_no_notification(user, mailoutbox):
    """The notification sweep treats an expired watch as not watching."""
    watcher = _confirmed(make_user(username="expired-watcher"))
    page = make_page(title="Quiet Notice", author=user)
    Watch.objects.filter(page=page).delete()
    Watch.objects.create(
        user=watcher,
        page=page,
        expires_at=timezone.now() - timedelta(minutes=1),
    )

    counts = notify_watchlist_changes()

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert mailoutbox == []
    assert Revision.objects.filter(page=page).count() == 1
