"""Tests for protection-expiry email notifications."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.core.models.protection import PageProtection
from apps.core.models.site import SiteConfig
from apps.user.models import ProtectionExpiryNotice, UserPreferences, Watch
from apps.user.services.protection_notifications import notify_protection_expiry
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _confirmed(user, *, allow: bool = True):
    """Give ``user`` a confirmed address and an explicit email preference."""
    user.email = f"{user.username}@example.com"
    user.email_confirmed_at = timezone.now()
    user.is_active = True
    user.save(update_fields=["email", "email_confirmed_at", "is_active"])
    UserPreferences.objects.update_or_create(user=user, defaults={"email_allow": allow})
    return user


def _protection(page, *, set_by=None, expires_at, action: str = "edit"):
    """Create one protection row directly, bypassing revision bookkeeping."""
    return PageProtection.objects.create(
        page=page,
        action=action,
        level="sysop",
        expires_at=expires_at,
        set_by=set_by,
        set_by_name=getattr(set_by, "username", ""),
    )


def _page(title: str, author):
    """Create a page and drop the automatic author watch row."""
    page = make_page(title=title, author=author)
    Watch.objects.filter(page=page).delete()
    return page


def test_soon_and_expired_windows_send_and_are_classified(user, mailoutbox):
    """Rows inside the warning window and past due each send one notice."""
    now = timezone.now()
    page = _page("Notice Page", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(page, set_by=protector, expires_at=now + timedelta(days=2))
    _protection(
        page,
        set_by=protector,
        expires_at=now - timedelta(hours=1),
        action="move",
    )

    counts = notify_protection_expiry(now=now, warning_days=7)

    assert counts == {"sent": 2, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 2
    assert set(ProtectionExpiryNotice.objects.values_list("kind", flat=True)) == {
        "soon",
        "expired",
    }
    assert all(message.to == [protector.email] for message in mailoutbox)


def test_far_future_protection_is_outside_the_window(user, mailoutbox):
    """A protection beyond the warning window is ignored completely."""
    page = _page("Distant Protection", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=30),
    )

    counts = notify_protection_expiry(warning_days=7)

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 0


def test_second_run_dedupes(user, mailoutbox):
    """The notice row makes a repeated sweep idempotent."""
    page = _page("Dedupe Page", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )

    first = notify_protection_expiry()
    second = notify_protection_expiry()

    assert first["sent"] == 1
    assert second == {"sent": 0, "skipped": 1, "failed": 0}
    assert len(mailoutbox) == 1
    assert ProtectionExpiryNotice.objects.count() == 1


def test_replayed_dedupe_insert_is_not_counted_as_sent(user, mailoutbox, monkeypatch):
    """A notice row inserted between the check and the insert is skipped, not sent."""
    from apps.user.services import protection_notifications

    now = timezone.now()
    page = _page("Replay Page", author=user)
    protector = _confirmed(make_user(username="protector"))
    protection = _protection(page, set_by=protector, expires_at=now + timedelta(days=2))
    ProtectionExpiryNotice.objects.create(
        protection=protection,
        user=protector,
        kind="soon",
        expires_at=protection.expires_at,
    )
    # Simulate losing the race: the pre-check misses the concurrent row.
    monkeypatch.setattr(protection_notifications, "_already_notified", lambda *args: False)

    counts = notify_protection_expiry(now=now, warning_days=7)

    assert counts == {"sent": 0, "skipped": 1, "failed": 0}
    assert len(mailoutbox) == 1
    assert ProtectionExpiryNotice.objects.count() == 1


def test_opt_out_unconfirmed_deleted_and_inactive_recipients_are_skipped(user, mailoutbox):
    """Only active, confirmed, opted-in accounts receive the message."""
    page = _page("Gated Recipients", author=user)
    protector = _confirmed(make_user(username="protector"))
    active = _confirmed(make_user(username="active-watcher"))
    opted_out = _confirmed(make_user(username="optout-watcher"), allow=False)
    unconfirmed = make_user(username="unconfirmed-watcher")
    unconfirmed.email = "unconfirmed@example.com"
    unconfirmed.save(update_fields=["email"])
    deleted = _confirmed(make_user(username="deleted-watcher"))
    deleted.is_deleted = True
    deleted.save(update_fields=["is_deleted"])
    inactive = _confirmed(make_user(username="inactive-watcher"))
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    for watcher in (active, opted_out, unconfirmed, deleted, inactive):
        Watch.objects.create(user=watcher, page=page)

    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )

    counts = notify_protection_expiry()

    assert counts["sent"] == 2
    assert counts["skipped"] == 4
    assert {message.to[0] for message in mailoutbox} == {protector.email, active.email}


def test_deleting_the_protection_cascades_notices(user):
    """Removing a protection removes the dedupe rows that point at it."""
    page = _page("Cascade Page", author=user)
    protector = _confirmed(make_user(username="protector"))
    protection = _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )
    notify_protection_expiry()
    assert ProtectionExpiryNotice.objects.count() == 1

    protection.delete()

    assert ProtectionExpiryNotice.objects.count() == 0


def test_email_disabled_skips_everyone(user, mailoutbox):
    """The site switch suppresses all notices without recording a send."""
    site = SiteConfig.get_solo()
    site.email_enabled = False
    site.save(update_fields=["email_enabled"])
    page = _page("No Mail Page", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )

    counts = notify_protection_expiry()

    assert counts == {"sent": 0, "skipped": 1, "failed": 0}
    assert len(mailoutbox) == 0
    assert ProtectionExpiryNotice.objects.count() == 0


def test_changing_the_expiry_notifies_again(user, mailoutbox):
    """A new expiry date is a distinct notice even for the same protection."""
    page = _page("Changed Expiry", author=user)
    protector = _confirmed(make_user(username="protector"))
    protection = _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )
    assert notify_protection_expiry()["sent"] == 1

    PageProtection.objects.filter(pk=protection.pk).update(
        expires_at=timezone.now() + timedelta(days=3)
    )

    assert notify_protection_expiry()["sent"] == 1
    assert len(mailoutbox) == 2
    assert ProtectionExpiryNotice.objects.count() == 2


def test_failed_delivery_is_counted_and_left_retryable(user, monkeypatch):
    """A mail-backend error is reported and no dedupe row is written."""
    page = _page("Broken Mail", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )
    monkeypatch.setattr("apps.user.services.email.send_mail", lambda **kwargs: 1 / 0)

    counts = notify_protection_expiry()

    assert counts == {"sent": 0, "skipped": 0, "failed": 1}
    assert ProtectionExpiryNotice.objects.count() == 0


def test_deleted_page_is_skipped(user, mailoutbox):
    """A soft-deleted page does not reveal itself through a notification."""
    page = _page("Deleted Notice Page", author=user)
    page.is_deleted = True
    page.save(update_fields=["is_deleted"])
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )

    counts = notify_protection_expiry()

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 0


def test_suppressed_page_is_skipped(user, mailoutbox):
    """A suppressed page does not leak its title through a notice."""
    page = _page("Suppressed Notice Page", author=user)
    page.is_suppressed = True
    page.save(update_fields=["is_suppressed"])
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )

    counts = notify_protection_expiry()

    assert counts == {"sent": 0, "skipped": 0, "failed": 0}
    assert len(mailoutbox) == 0


def test_links_use_the_configured_site_url(user, mailoutbox, settings):
    """Messages link to the page and the protection log through DJANKI_SITE_URL."""
    settings.DJANKI_SITE_URL = "https://wiki.example"
    page = _page("Notify Links", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )

    notify_protection_expiry()

    body = mailoutbox[0].body
    assert "https://wiki.example/wiki/Notify_Links" in body
    assert "https://wiki.example/special/protection-log/" in body


def test_command_reports_counts(user):
    """The management command prints the sent/skipped/failed summary."""
    page = _page("Command Page", author=user)
    protector = _confirmed(make_user(username="protector"))
    _protection(
        page,
        set_by=protector,
        expires_at=timezone.now() + timedelta(days=2),
    )
    output = StringIO()

    call_command("notify_protection_expiry", stdout=output)

    assert "sent=1 skipped=0 failed=0" in output.getvalue()
