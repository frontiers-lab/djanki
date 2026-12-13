"""Tests for watchlist change email notifications."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from apps.core.models.revision import Revision
from apps.core.models.site import SiteConfig
from apps.user.models import UserPreferences, Watch, WatchlistNotice
from apps.user.services.email import send_watchlist_change_email
from apps.user.services.preferences import get_preferences
from apps.user.services.watchlist_notifications import notify_watchlist_changes
from common.hooks import hook_registry
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _confirmed(user, *, allow: bool = True, watchlist_email: bool = True):
    """Give ``user`` a confirmed address and explicit email opt-ins."""
    user.email = f"{user.username}@example.com"
    user.email_confirmed_at = timezone.now()
    user.is_active = True
    user.save(update_fields=["email", "email_confirmed_at", "is_active"])
    UserPreferences.objects.update_or_create(
        user=user,
        defaults={"email_allow": allow, "watchlist_email": watchlist_email},
    )
    return user


def _page(title: str, *, author, watchers=()):
    """Create a page, drop the automatic author watch, and add ``watchers``."""
    page = make_page(title=title, author=author)
    Watch.objects.filter(page=page).delete()
    for watcher in watchers:
        Watch.objects.create(user=watcher, page=page)
    return page


def test_each_watcher_gets_one_message(user, mailoutbox):
    """One eligible watcher receives exactly one message for the revision."""
    author = make_user(username="editor", superuser=True)
    first = _confirmed(make_user(username="watcher-one"))
    second = _confirmed(make_user(username="watcher-two"))
    _page("Watch Notice", author=author, watchers=(first, second))

    counts = notify_watchlist_changes()

    assert counts == {"sent": 2, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 2
    assert {message.to[0] for message in mailoutbox} == {first.email, second.email}
    assert WatchlistNotice.objects.count() == 2
    body = mailoutbox[0].body
    assert "Watch Notice" in body
    assert "editor" in body
    assert "/r/" in body


def test_author_is_not_notified(user, mailoutbox):
    """The editor's own watch of the page does not produce a self-notification."""
    author = _confirmed(make_user(username="self-editor", superuser=True))
    page = make_page(title="Self Edit", author=author)
    assert Watch.objects.filter(user=author, page=page).exists()

    counts = notify_watchlist_changes()

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 0
    assert WatchlistNotice.objects.count() == 0


def test_watcher_without_the_opt_in_is_skipped(user, mailoutbox):
    """A watcher who has not enabled watchlist email receives nothing."""
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="quiet-watcher"), watchlist_email=False)
    _page("Opt-in Page", author=author, watchers=(watcher,))

    counts = notify_watchlist_changes()

    assert counts == {"sent": 0, "skipped": 1, "failed": 0}
    assert len(mailoutbox) == 0
    assert WatchlistNotice.objects.count() == 0


def test_unconfirmed_deleted_and_inactive_watchers_are_skipped(user, mailoutbox):
    """Only active, confirmed watchers with a usable address are notified."""
    author = make_user(username="editor", superuser=True)
    active = _confirmed(make_user(username="active-watcher"))
    unconfirmed = make_user(username="unconfirmed-watcher")
    unconfirmed.email = "unconfirmed@example.com"
    unconfirmed.save(update_fields=["email"])
    UserPreferences.objects.create(user=unconfirmed, watchlist_email=True)
    deleted = _confirmed(make_user(username="deleted-watcher"))
    deleted.is_deleted = True
    deleted.save(update_fields=["is_deleted"])
    inactive = _confirmed(make_user(username="inactive-watcher"))
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    _page(
        "Gated Watchers",
        author=author,
        watchers=(active, unconfirmed, deleted, inactive),
    )

    counts = notify_watchlist_changes()

    assert counts == {"sent": 1, "skipped": 3, "failed": 0}
    assert [message.to[0] for message in mailoutbox] == [active.email]


def test_email_disabled_skips_everyone(user, mailoutbox):
    """The site switch suppresses delivery and records no notice."""
    site = SiteConfig.get_solo()
    site.email_enabled = False
    site.save(update_fields=["email_enabled"])
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    _page("No Mail Page", author=author, watchers=(watcher,))

    counts = notify_watchlist_changes()

    assert counts == {"sent": 0, "skipped": 1, "failed": 0}
    assert len(mailoutbox) == 0
    assert WatchlistNotice.objects.count() == 0


@pytest.mark.parametrize("state", ["deleted-page", "suppressed-page", "suppressed-revision"])
def test_hidden_content_never_leaks(user, mailoutbox, state):
    """Deleted/suppressed pages and suppressed revisions send nothing at all."""
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    page = _page("Hidden Watch Page", author=author, watchers=(watcher,))
    if state == "deleted-page":
        page.is_deleted = True
        page.save(update_fields=["is_deleted"])
    elif state == "suppressed-page":
        page.is_suppressed = True
        page.save(update_fields=["is_suppressed"])
    else:
        assert page.current_revision_id is not None
        Revision.objects.filter(pk=page.current_revision_id).update(suppressed=True)

    counts = notify_watchlist_changes()

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 0
    assert WatchlistNotice.objects.count() == 0


def test_replay_is_deduped(user, mailoutbox):
    """A second sweep sees the notice row and sends nothing again."""
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    _page("Replay Page", author=author, watchers=(watcher,))

    first = notify_watchlist_changes()
    second = notify_watchlist_changes()

    assert first == {"sent": 1, "skipped": 0, "failed": 0}
    assert second == {"sent": 0, "skipped": 1, "failed": 0}
    assert len(mailoutbox) == 1
    assert WatchlistNotice.objects.count() == 1


def test_failed_delivery_is_retried(user, mailoutbox, monkeypatch):
    """A delivery error leaves no notice so the next run sends successfully."""
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    _page("Retry Page", author=author, watchers=(watcher,))

    def fail(**kwargs):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(
        "apps.user.services.watchlist_notifications.send_watchlist_change_email",
        fail,
    )
    failed = notify_watchlist_changes()

    assert failed == {"sent": 0, "skipped": 0, "failed": 1}
    assert WatchlistNotice.objects.count() == 0

    monkeypatch.setattr(
        "apps.user.services.watchlist_notifications.send_watchlist_change_email",
        send_watchlist_change_email,
    )
    retried = notify_watchlist_changes()

    assert retried == {"sent": 1, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 1
    assert WatchlistNotice.objects.count() == 1


def test_limit_bounds_one_pass(user, mailoutbox):
    """``limit`` examines only that many revision events."""
    author = make_user(username="editor", superuser=True)
    first = _confirmed(make_user(username="watcher-one"))
    second = _confirmed(make_user(username="watcher-two"))
    _page("Limit One", author=author, watchers=(first,))
    _page("Limit Two", author=author, watchers=(second,))

    counts = notify_watchlist_changes(limit=1)

    assert counts == {"sent": 1, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 1
    assert WatchlistNotice.objects.count() == 1


def test_unwatched_page_sends_nothing(user, mailoutbox):
    """A revision on a page with no watchers produces no notice row."""
    author = make_user(username="editor", superuser=True)
    _page("Unwatched Page", author=author)

    counts = notify_watchlist_changes()

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 0
    assert WatchlistNotice.objects.count() == 0


def test_links_use_the_configured_site_url(user, mailoutbox, settings):
    """Messages link to the page and revision through ``DJANKI_SITE_URL``."""
    settings.DJANKI_SITE_URL = "https://wiki.example"
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    page = _page("Linked Watch Page", author=author, watchers=(watcher,))

    notify_watchlist_changes()

    body = mailoutbox[0].body
    assert "https://wiki.example/wiki/Linked_Watch_Page" in body
    assert f"https://wiki.example/r/{page.current_revision_id}" in body


def test_command_reports_counts(user):
    """The management command prints the sent/skipped/failed summary."""
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    _page("Command Watch Page", author=author, watchers=(watcher,))
    output = StringIO()

    call_command("notify_watchlist", stdout=output)

    assert "sent=1 skipped=0 failed=0" in output.getvalue()


def test_message_passes_the_email_send_filter(user, mailoutbox):
    """Watchlist mail is a normal envelope and the ``email.send`` filter sees it."""
    author = make_user(username="editor", superuser=True)
    watcher = _confirmed(make_user(username="watcher"))
    _page("Filtered Watch Page", author=author, watchers=(watcher,))
    captured: list[tuple[dict[str, object], str]] = []

    def capture(value, *, actor=None, kind=None):
        captured.append((dict(value), str(kind)))
        return value

    hook_registry.register("email.send", "test.watchlist_capture", capture)
    try:
        counts = notify_watchlist_changes()
    finally:
        hook_registry.unregister("email.send", "test.watchlist_capture")

    assert counts == {"sent": 1, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 1
    assert captured[0][1] == "watchlist_change"
    assert captured[0][0]["to"] == [watcher.email]
    assert captured[0][0]["subject"] == "[Djanki] Filtered Watch Page was changed"


def test_preferences_form_saves_the_opt_in(user):
    """The watchlist preference tab persists the email checkbox in both states."""
    client = Client()
    client.force_login(user)
    base = {
        "section": "watchlist",
        "days": "7",
        "limit": "50",
        "watch_on_edit": "on",
        "watch_on_create": "on",
    }

    enabled = client.post("/preferences/", {**base, "watchlist_email": "on"})
    assert enabled.status_code == 302
    assert get_preferences(user).watchlist_email is True

    disabled = client.post("/preferences/", base)
    assert disabled.status_code == 302
    assert get_preferences(user).watchlist_email is False
