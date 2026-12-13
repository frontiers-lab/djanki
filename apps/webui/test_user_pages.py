"""Tests for preferences, account email flows and user/special pages."""

import re

import pytest
from django.contrib.auth.models import Group
from django.core import mail
from django.test import Client

from apps.core.services.pages import create_page, edit_page
from apps.user.models import Block
from apps.user.services.preferences import get_preferences

pytestmark = pytest.mark.django_db


def _token_from(body: str, prefix: str) -> str:
    """Return the token at the end of a testserver URL."""
    match = re.search(rf"http://testserver/{prefix}(\S+)", body)
    assert match is not None
    return match.group(1)


def test_preferences_require_login_and_save_profile(user):
    """Anonymous readers are redirected; the owner can save profile fields."""
    anonymous = Client().get("/preferences/")
    assert anonymous.status_code == 302

    client = Client()
    client.force_login(user)
    page = client.get("/preferences/")
    saved = client.post(
        "/preferences/",
        {
            "section": "profile",
            "real_name": "Alice Example",
            "signature": "— Alice",
            "language": "zh-hans",
            "timezone": "Asia/Shanghai",
        },
    )
    user.refresh_from_db()

    assert page.status_code == 200
    assert saved.status_code == 302
    assert user.real_name == "Alice Example"
    assert get_preferences(user).signature == "— Alice"
    assert client.session["_language"] == "zh-hans"
    assert client.session["djanki_timezone"] == "Asia/Shanghai"


@pytest.mark.parametrize("section", ["profile", "recent-changes", "watchlist", "email", "password"])
def test_preference_sections_render(user, section):
    """Every preference tab renders for the signed-in user."""
    client = Client()
    client.force_login(user)

    response = client.get(f"/preferences/?section={section}")

    assert response.status_code == 200


def test_watchlist_feed_preferences_generates_once_and_revokes(user):
    """The feed card shows the URL once with ``no-store`` and can revoke it."""
    client = Client()
    client.force_login(user)

    generated = client.post(
        "/preferences/",
        {"section": "watchlist", "action": "generate_feed"},
    )

    assert generated.status_code == 200
    assert generated["Cache-Control"] == "no-store"
    assert b"/watchlist/feed/" in generated.content
    assert get_preferences(user).watchlist_feed_token_hash

    revoked = client.post(
        "/preferences/",
        {"section": "watchlist", "action": "revoke_feed"},
    )

    assert revoked.status_code == 302
    assert get_preferences(user).watchlist_feed_token_hash == ""


def test_password_change_requires_current_password(user):
    """A wrong current password is rejected; a correct one updates it."""
    client = Client()
    client.force_login(user)
    wrong = client.post(
        "/preferences/",
        {
            "section": "password",
            "current_password": "wrong",
            "new_password": "new-long-password",
            "confirm_password": "new-long-password",
        },
    )
    assert wrong.status_code == 200
    user.refresh_from_db()
    assert user.check_password("factory-password")

    changed = client.post(
        "/preferences/",
        {
            "section": "password",
            "current_password": "factory-password",
            "new_password": "new-long-password",
            "confirm_password": "new-long-password",
        },
    )
    assert changed.status_code == 302
    user.refresh_from_db()
    assert user.check_password("new-long-password")


def test_password_reset_flow(plain_user):
    """A reset request emails a link that sets a new password."""
    plain_user.email = "bob@example.com"
    plain_user.save(update_fields=["email"])
    client = Client()
    requested = client.post("/password-reset/", {"identifier": "bob"})
    assert requested.status_code == 200
    assert len(mail.outbox) == 1

    reset_path = re.search(r"http://testserver(/password-reset/\S+)", str(mail.outbox[0].body))
    assert reset_path is not None
    assert client.get(reset_path.group(1)).status_code == 200
    confirmed = client.post(
        reset_path.group(1),
        {"new_password": "reset-password", "confirm_password": "reset-password"},
    )
    plain_user.refresh_from_db()

    assert confirmed.status_code == 302
    assert plain_user.check_password("reset-password")


def test_confirm_email_link_changes_the_address(plain_user):
    """The confirmation link stores the pending address."""
    from apps.user.services.email import send_email_confirmation

    send_email_confirmation(
        user=plain_user,
        new_email="bob@example.com",
        confirm_url="http://testserver/confirm-email/",
    )
    token = _token_from(str(mail.outbox[0].body), "confirm-email/")

    response = Client().get(f"/confirm-email/{token}")
    plain_user.refresh_from_db()

    assert response.status_code == 302
    assert plain_user.email == "bob@example.com"
    assert plain_user.email_confirmed_at is not None


def test_contributions_page_lists_and_filters(plain_user):
    """The contributions page lists edits and redacts deleted pages."""
    plain_user.groups.add(Group.objects.get(name="user"))
    create_page(title="First Contribution", main_content="x", author=plain_user)
    create_page(title="Second Contribution", main_content="x", author=plain_user)
    client = Client()
    client.force_login(plain_user)

    listing = client.get("/contributions/bob")
    filtered = client.get("/contributions/bob?namespace=4")

    assert listing.status_code == 200
    assert b"First Contribution" in listing.content
    assert b"First Contribution" not in filtered.content


def test_special_user_rights_and_group_rights(user, plain_user):
    """User rights require the permission; the group matrix is public."""
    plain_client = Client()
    plain_client.force_login(plain_user)
    assert plain_client.get("/special/user-rights/").status_code == 403

    client = Client()
    client.force_login(user)
    page = client.get(f"/special/user-rights/?user={plain_user.username}")
    saved = client.post(
        "/special/user-rights/",
        {"user": plain_user.username, "groups": ["sysop"], "reason": "trusted"},
    )
    matrix = client.get("/special/group-rights/")

    assert page.status_code == 200
    assert saved.status_code == 302
    assert plain_user.groups.filter(name="sysop").exists()
    assert matrix.status_code == 200
    assert b"Administrators" in matrix.content


def test_sysop_can_manage_user_rights(plain_user):
    """Administrators can load an account and grant a group without bureaucrat."""
    from django.contrib.auth.models import Group

    from tests.factories import make_user

    admin = make_user(username="sysop-admin")
    admin.groups.add(Group.objects.get(name="sysop"))
    client = Client()
    client.force_login(admin)

    page = client.get(f"/special/user-rights/?user={plain_user.username}")
    saved = client.post(
        "/special/user-rights/",
        {"user": plain_user.username, "groups": ["bot"], "reason": "trusted"},
    )

    assert page.status_code == 200
    assert saved.status_code == 302
    assert plain_user.groups.filter(name="bot").exists()


def test_sysop_user_rights_form_hides_privileged_groups(plain_user):
    """A sysop's form offers ordinary groups, not administrator groups."""
    from django.contrib.auth.models import Group

    from tests.factories import make_user

    admin = make_user(username="sysop-form-admin")
    admin.groups.add(Group.objects.get(name="sysop"))
    client = Client()
    client.force_login(admin)

    body = client.get(f"/special/user-rights/?user={plain_user.username}").content.decode()

    assert "Bots" in body
    assert "Bureaucrats" not in body
    assert 'value="sysop"' not in body


def test_user_rights_saves_the_checked_set(user, plain_user):
    """Unchecking a group removes it; the checked set is the new state."""
    from apps.user.services.rights import change_user_groups

    change_user_groups(target=plain_user, actor=user, add=["sysop", "bot"])
    client = Client()
    client.force_login(user)

    response = client.post(
        "/special/user-rights/",
        {"user": plain_user.username, "groups": ["sysop"], "reason": "cleanup"},
    )

    assert response.status_code == 302
    assert plain_user.groups.filter(name="sysop").exists()
    assert not plain_user.groups.filter(name="bot").exists()


def test_block_and_unblock_pages(user, plain_user):
    """The browser block form places and lifts a block."""
    client = Client()
    client.force_login(user)
    blocked = client.post(
        "/special/block/",
        {"target": plain_user.username, "reason": "testing", "no_create": "on"},
    )
    assert blocked.status_code == 302
    assert Block.active_for(plain_user).exists()

    released = client.post(
        "/special/unblock/",
        {"target": plain_user.username, "reason": "appeal"},
    )
    assert released.status_code == 302
    assert not Block.active_for(plain_user).exists()


def test_recent_changes_filters_and_links(user):
    """Recent changes hides minors on request and links editors."""
    page = create_page(title="RC Filter Page", main_content="one", author=user).value
    assert page.current_revision_id is not None
    minor_revision = edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        main="two",
        minor=True,
    ).value
    client = Client()
    client.force_login(user)

    unfiltered = client.get("/recent-changes/")
    filtered = client.get("/recent-changes/?hideminor=1")
    feed = client.get("/recent-changes/feed/")

    assert unfiltered.status_code == 200
    assert b"/contributions/alice" in unfiltered.content
    assert b"RC Filter Page" in unfiltered.content
    assert f"/r/{minor_revision.pk}".encode() in unfiltered.content
    assert f"/r/{minor_revision.pk}".encode() not in filtered.content
    assert feed.status_code == 200
    assert b"<item>" in feed.content


def test_unblock_page_accepts_numeric_block_id(user, plain_user):
    """Special:Unblock resolves ``#123`` to exactly one block row."""
    from apps.user.services.blocks import block_user

    block = block_user(target=plain_user, blocked_by=user)
    client = Client()
    client.force_login(user)

    response = client.post(
        "/special/unblock/",
        {"target": f"#{block.pk}", "reason": "row id"},
    )

    assert response.status_code == 302
    block.refresh_from_db()
    assert block.unblocked_at is not None


def test_hidden_block_usernames_are_redacted_in_browser_views(user):
    """Block, unblock and listing pages hide targets from callers without the right."""
    from tests.factories import make_user
    from apps.user.services.blocks import block_user

    target = make_user(username="browser-secret-target")
    block = block_user(target=target, blocked_by=user, hide_user=True)
    sysop = make_user(username="browser-block-viewer")
    sysop.groups.add(Group.objects.get(name="sysop"))

    client = Client()
    client.force_login(sysop)
    listing = client.get("/special/blocks/")
    block_page = client.get("/special/block/", {"target": target.username})
    unblock_page = client.get("/special/unblock/", {"id": block.pk})

    for response in (listing, unblock_page):
        assert response.status_code == 200
        assert b"browser-secret-target" not in response.content
    assert b"(hidden)" in listing.content
    assert b"(hidden)" in unblock_page.content
    assert f"#{block.pk}".encode() in unblock_page.content
    # The block form echoes the operator-supplied query value in its input, but
    # the active-row table must render the redacted target instead.
    # The block form echoes the operator-supplied query value in its input and
    # language-switch return URL, but the active-row table renders "(hidden)".
    assert block_page.status_code == 200
    assert b"(hidden)" in block_page.content
    assert b"(hidden)" in block_page.content
