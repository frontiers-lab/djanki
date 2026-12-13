"""Tests for in-app notifications, preferences and the notification centre."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import Group
from django.test import Client

from apps.core.models.outbox import OutboxEvent
from apps.echo.models import Notification
from apps.echo.services.notifications import (
    mark_all_read,
    mark_read,
    notify_watched_revision,
    notifications_enabled,
    unread_notification_count,
    update_notification_preference,
)
from apps.user.services.blocks import block_user
from apps.core.services.patrol import patrol_revision
from apps.core.services.rollback import rollback_page
from apps.user.models import Watch
from tests.factories import make_page, make_revision, make_user

pytestmark = pytest.mark.django_db


def _editor(username: str):
    """Create a regular account with the standard editor group."""
    user = make_user(username=username)
    user.groups.add(Group.objects.get(name="user"))
    return user


def _watch(page, watcher) -> None:
    """Make ``watcher`` the only watcher of ``page``."""
    Watch.objects.filter(page=page).delete()
    Watch.objects.create(user=watcher, page=page)


def test_revision_notifies_other_watchers():
    """A watcher gets one in-app row for a new revision, with page and revid."""
    author = _editor("notify-author")
    watcher = make_user(username="notify-watcher")
    page = make_page(title="Notify Page", author=author)
    _watch(page, watcher)

    revision = make_revision(page, author=author, main="Changed text")

    notification = Notification.objects.get(recipient=watcher)
    assert notification.notification_type == "watch"
    assert notification.target_revision_id == revision.pk
    assert notification.target_page_id == page.pk
    assert notification.target_page_title == "Notify Page"
    assert notification.read_at is None
    assert "notify-author" in notification.title


def test_author_does_not_notify_themselves():
    """The editor's automatic watch of their own page produces no notification."""
    author = _editor("self-author")
    page = make_page(title="Self Notify", author=author)
    assert Watch.objects.filter(user=author, page=page).exists()

    make_revision(page, author=author, main="Second")

    assert not Notification.objects.filter(recipient=author).exists()


def test_hidden_page_and_revision_produce_nothing():
    """Deleted or suppressed targets never leak a title or editor name."""
    author = _editor("hidden-author")
    watcher = make_user(username="hidden-watcher")
    page = make_page(title="Hidden Notify", author=author)
    _watch(page, watcher)
    revision = make_revision(page, author=author, main="Hidden later")
    Notification.objects.all().delete()

    revision.suppressed = True
    revision.save(update_fields=["suppressed"])
    assert notify_watched_revision(page=page, revision=revision, actor=author) == 0

    revision.suppressed = False
    revision.deleted = True
    revision.save(update_fields=["suppressed", "deleted"])
    assert notify_watched_revision(page=page, revision=revision, actor=author) == 0

    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])
    assert notify_watched_revision(page=page, revision=revision, actor=author) == 0
    assert not Notification.objects.exists()


def test_watch_notification_dedupes_per_revision():
    """Running the fan-out twice for one revision writes one row."""
    author = _editor("dedupe-author")
    watcher = make_user(username="dedupe-watcher")
    page = make_page(title="Dedupe Notify", author=author)
    _watch(page, watcher)
    revision = make_revision(page, author=author, main="Dedupe")
    Notification.objects.all().delete()

    assert notify_watched_revision(page=page, revision=revision, actor=author) == 1
    assert notify_watched_revision(page=page, revision=revision, actor=author) == 0

    assert Notification.objects.filter(recipient=watcher).count() == 1


def test_preference_disables_in_app_delivery():
    """A watcher who turned in-app delivery off receives no row."""
    author = _editor("pref-author")
    watcher = make_user(username="pref-watcher")
    page = make_page(title="Preference Notify", author=author)
    _watch(page, watcher)
    update_notification_preference(watcher, in_app=False)
    assert notifications_enabled(watcher) is False

    make_revision(page, author=author, main="No notification")

    assert not Notification.objects.filter(recipient=watcher).exists()


def test_patrol_notifies_the_revision_author():
    """A patrol by another user creates a patrol notification for the author."""
    author = _editor("patrol-author")
    admin = make_user(username="patrol-admin", superuser=True)
    page = make_page(title="Patrol Notify", author=author)
    revision = make_revision(page, author=author, main="Patrol me")
    Notification.objects.all().delete()

    patrol_revision(revision_id=revision.pk, actor=admin)

    notification = Notification.objects.get(recipient=author)
    assert notification.notification_type == "patrol"
    assert notification.target_revision_id == revision.pk


def test_rollback_notifies_the_target_editor():
    """Rolling back a user's run notifies that user."""
    admin = make_user(username="rollback-admin", superuser=True)
    target = _editor("rollback-target")
    page = make_page(title="Rollback Notify", author=admin)
    revision = make_revision(page, author=target, main="Target edit")
    Notification.objects.all().delete()

    rollback_page(
        page_id=page.pk,
        actor=admin,
        target_user=target,
        base_revid=revision.pk,
        summary="Undo",
    )

    notification = Notification.objects.get(
        recipient=target,
        notification_type="rollback",
    )
    assert "Rollback Notify" in notification.title


def test_block_notifies_the_target_account():
    """A direct user block creates one block notification for the target."""
    admin = make_user(username="block-admin", superuser=True)
    target = make_user(username="block-target")

    block_user(target=target, blocked_by=admin, reason="Testing")

    notification = Notification.objects.get(recipient=target)
    assert notification.notification_type == "block"
    assert "Testing" in notification.body


def test_unread_count_and_mark_read():
    """Unread counting and per-notification read state are owner scoped."""
    user = make_user(username="reader")
    first = Notification.objects.create(
        recipient=user,
        notification_type="watch",
        title="First",
    )
    Notification.objects.create(
        recipient=user,
        notification_type="watch",
        title="Second",
    )
    assert unread_notification_count(user) == 2

    assert mark_read(user, first.pk) is True
    first.refresh_from_db()
    assert first.read_at is not None
    assert unread_notification_count(user) == 1

    assert mark_all_read(user) == 1
    assert unread_notification_count(user) == 0


def test_notifications_are_private():
    """A reader cannot list or mark another account's notifications."""
    owner = make_user(username="owner")
    other = make_user(username="other")
    mine = Notification.objects.create(
        recipient=owner,
        notification_type="watch",
        title="Owner message",
    )
    theirs = Notification.objects.create(
        recipient=other,
        notification_type="watch",
        title="Other message",
    )

    client = Client()
    client.force_login(owner)
    response = client.get("/notifications/")
    assert response.status_code == 200
    assert b"Owner message" in response.content
    assert b"Other message" not in response.content

    client.post("/notifications/", {"action": "mark_read", "notification_id": theirs.pk})
    theirs.refresh_from_db()
    assert theirs.read_at is None
    mine.refresh_from_db()
    assert mine.read_at is None


def test_notifications_require_sign_in():
    """The notification centre redirects an anonymous reader to sign in."""
    response = Client().get("/notifications/")
    assert response.status_code == 302
    assert "/login/" in response["Location"]


def test_notification_centre_filters_unread_and_marks_all():
    """The unread filter and mark-all action work through the browser view."""
    user = make_user(username="centre-user")
    Notification.objects.create(recipient=user, notification_type="watch", title="First")
    Notification.objects.create(recipient=user, notification_type="watch", title="Second")
    client = Client()
    client.force_login(user)

    unread = client.get("/notifications/?unread=1")
    assert unread.status_code == 200
    assert b"First" in unread.content

    client.post("/notifications/", {"action": "mark_all_read"})
    assert unread_notification_count(user) == 0


def test_revision_creation_still_writes_the_outbox_event():
    """In-app fan-out never consumes or suppresses the revision event."""
    author = _editor("outbox-author")
    page = make_page(title="Outbox Notify", author=author)
    make_revision(page, author=author, main="Event")
    assert OutboxEvent.objects.filter(event_type="revision.created").exists()
