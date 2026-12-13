"""Browser tests for deletion, restoration, protection and suppression."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from apps.core.models.protection import PageProtection, ProtectionLog
from apps.core.services.pages import create_page, edit_page, suppress_revision
from apps.core.services.titles import resolve_title
from tests.factories import make_user

pytestmark = pytest.mark.django_db


def _base(page) -> int:
    """Return the page's current revision id, asserting it exists."""
    assert page.current_revision_id is not None
    return page.current_revision_id


def _reader():
    """Create an account that may read but holds no moderation rights."""
    reader = make_user(username="moderation-reader")
    reader.groups.add(Group.objects.get(name="user"))
    return reader


def test_page_actions_expose_delete_and_protect_to_permitted_users(user):
    """The page's More menu links moderation forms only for permitted callers."""
    create_page(title="Action Page", main_content="Body", author=user)
    client = Client()
    client.force_login(user)

    body = client.get("/wiki/Action_Page").content.decode()

    assert 'href="/delete/Action%20Page"' in body
    assert 'href="/protect/Action%20Page"' in body

    reader_client = Client()
    reader_client.force_login(_reader())
    reader_body = reader_client.get("/wiki/Action_Page").content.decode()

    assert 'href="/delete/Action%20Page"' not in reader_body
    assert 'href="/protect/Action%20Page"' not in reader_body


def test_delete_and_restore_round_trip_with_discoverable_listing(user):
    """Delete releases the title; the deleted listing finds it and restore rebinds it."""
    page = create_page(title="Round Trip Page", main_content="Text", author=user).value
    base_revid = _base(page)
    client = Client()
    client.force_login(user)

    deleted = client.post(
        "/delete/Round_Trip_Page",
        {"base_revid": base_revid, "reason": "cleanup"},
    )

    page.refresh_from_db()
    assert deleted.status_code == 302
    assert page.is_deleted is True

    missing = client.get("/wiki/Round_Trip_Page")
    missing_body = missing.content.decode()
    assert missing.status_code == 404
    assert "/undelete/Round%20Trip%20Page" in missing_body

    listing = client.get("/special/deleted-pages/")
    listing_body = listing.content.decode()
    assert listing.status_code == 200
    assert "Round Trip Page" in listing_body
    assert "/undelete/Round%20Trip%20Page" in listing_body

    form = client.get("/undelete/Round_Trip_Page")
    assert form.status_code == 200
    assert b'name="reason"' in form.content

    restored = client.post(
        "/undelete/Round_Trip_Page",
        {"base_revid": base_revid, "reason": "back"},
    )

    page.refresh_from_db()
    assert restored.status_code == 302
    assert restored["Location"] == "/wiki/Round%20Trip%20Page"
    assert page.is_deleted is False
    assert resolve_title("Round Trip Page").page.pk == page.pk


def test_moderation_routes_deny_callers_without_the_rights(user):
    """Readers cannot open delete/protect, restore, deleted-list or suppress actions."""
    live = create_page(title="Live Denied Page", main_content="Text", author=user).value
    page = create_page(title="Denied Page", main_content="Text", author=user).value
    base_revid = _base(page)
    superuser_client = Client()
    superuser_client.force_login(user)
    superuser_client.post(
        "/delete/Denied_Page",
        {"base_revid": base_revid, "reason": "hide"},
    )

    client = Client()
    client.force_login(_reader())

    assert client.get("/delete/Live_Denied_Page").status_code == 403
    assert client.get("/protect/Live_Denied_Page").status_code == 403
    assert client.get("/undelete/Denied_Page").status_code == 403
    assert client.get("/special/deleted-pages/").status_code == 403
    suppressed = client.post(
        f"/suppress/{_base(live)}",
        {"suppressed": "true"},
    )
    assert suppressed.status_code == 403


def test_moderation_posts_require_a_csrf_token(user):
    """Delete, protect and suppress reject a tokenless browser POST."""
    page = create_page(title="CSRF Page", main_content="Text", author=user).value
    base_revid = _base(page)
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)

    assert (
        client.post(
            "/delete/CSRF_Page",
            {"base_revid": base_revid, "reason": "x"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/protect/CSRF_Page",
            {"base_revid": base_revid, "edit_level": "sysop"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/suppress/{base_revid}",
            {"suppressed": "true"},
        ).status_code
        == 403
    )


def test_delete_rejects_a_stale_base_revision_and_preserves_the_reason(user):
    """A concurrent edit renders a conflict form and leaves the page live."""
    page = create_page(title="Stale Delete", main_content="Before", author=user).value
    stale_revid = _base(page)
    edit_page(page_id=page.pk, author=user, base_revid=stale_revid, main="After")
    client = Client()
    client.force_login(user)

    response = client.post(
        "/delete/Stale_Delete",
        {"base_revid": stale_revid, "reason": "My deletion reason"},
    )

    page.refresh_from_db()
    assert response.status_code == 409
    assert b"My deletion reason" in response.content
    assert page.is_deleted is False


def test_protect_form_sets_levels_and_expiry(user):
    """The protection form maps edit/move/create levels and one shared expiry."""
    page = create_page(title="Protected Page", main_content="Text", author=user).value
    expires = timezone.now() + timedelta(days=2)
    client = Client()
    client.force_login(user)

    response = client.post(
        "/protect/Protected_Page",
        {
            "base_revid": _base(page),
            "edit_level": "sysop",
            "move_level": "autoconfirmed",
            "create_level": "sysop",
            "expires": timezone.localtime(expires).strftime("%Y-%m-%dT%H:%M"),
            "reason": "edit war",
        },
    )

    assert response.status_code == 302
    assert PageProtection.objects.get(page=page, action="edit").level == "sysop"
    assert PageProtection.objects.get(page=page, action="move").level == "autoconfirmed"
    assert PageProtection.objects.get(page=page, action="create").level == "sysop"
    assert PageProtection.objects.get(page=page, action="edit").expires_at is not None
    assert ProtectionLog.objects.filter(
        page=page,
        action="edit",
        old_level="open",
        new_level="sysop",
        reason="edit war",
    ).exists()


def test_protect_rejects_a_past_expiry(user):
    """The browser form rejects a past timestamp before the service is called."""
    page = create_page(title="Past Expiry", main_content="Text", author=user).value
    past = timezone.now() - timedelta(days=1)
    client = Client()
    client.force_login(user)

    response = client.post(
        "/protect/Past_Expiry",
        {
            "base_revid": _base(page),
            "edit_level": "sysop",
            "move_level": "open",
            "create_level": "open",
            "expires": timezone.localtime(past).strftime("%Y-%m-%dT%H:%M"),
        },
    )

    assert response.status_code == 400
    assert not PageProtection.objects.filter(page=page).exists()


def test_suppression_is_hidden_from_readers_and_toggleable_by_reviewers(user):
    """History and permalinks hide suppressed revisions unless the caller may review them."""
    page = create_page(
        title="Suppress Flow",
        main_content="first",
        author=user,
        comment="secret history",
    ).value
    first = page.current_revision
    assert first is not None
    second = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=first.pk,
        main="second",
        comment="current history",
    ).value
    suppress_revision(revision_id=first.pk, author=user, suppressed=True)

    reader_client = Client()
    reader_client.force_login(_reader())
    reader_history = reader_client.get("/history/Suppress_Flow").content.decode()

    assert "secret history" not in reader_history
    assert "current history" in reader_history
    assert reader_client.get(f"/r/{first.pk}").status_code == 404

    reviewer_client = Client()
    reviewer_client.force_login(user)
    reviewer_history = reviewer_client.get("/history/Suppress_Flow").content.decode()

    assert "secret history" in reviewer_history
    assert f"/suppress/{first.pk}" in reviewer_history
    assert reviewer_client.get(f"/r/{first.pk}").status_code == 200

    restored = reviewer_client.post(
        f"/suppress/{first.pk}",
        {"suppressed": "false", "reason": "mistake", "next": "/history/Suppress_Flow"},
    )

    first.refresh_from_db()
    assert restored.status_code == 302
    assert first.suppressed is False
    assert "secret history" in reader_client.get("/history/Suppress_Flow").content.decode()

    assert second.suppressed is False
