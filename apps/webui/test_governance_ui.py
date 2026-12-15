"""Native governance UI tests for issue #27 (no Django admin)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group
from django.test import Client
from django.utils import timezone

from apps.checkuser.models import CheckUserEvent
from apps.core.models.job import Job
from apps.core.models.outbox import OutboxEvent
from apps.core.models.site import SiteConfig
from apps.core.models.tag import ChangeTag, RevisionTag
from apps.core.services.pages import create_page, edit_page
from apps.core.services.titles import resolve_title
from apps.user.models import ApiToken, BotCredential, UserSession, WikiUser
from apps.user.services.credentials import create_bot_credential
from apps.user.services.tokens import create_api_token
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def _client(user) -> Client:
    """Return a browser client signed in as ``user``."""
    client = Client()
    client.force_login(user)
    return client


def _reader(username: str = "gov-reader"):
    """Create a read-only account."""
    reader = make_user(username=username)
    reader.groups.add(Group.objects.get(name="user"))
    return reader


def test_site_config_page_saves_and_gates(user):
    """Site config edits persist; readers are denied (items 1 and 6)."""
    client = _client(user)
    response = client.post(
        "/special/site-config/",
        {
            "site_name": "Governance Wiki",
            "anonymous_read": "on",
            "open_registration": "",
            "email_enabled": "on",
            "autoconfirm_age_days": "7",
            "autoconfirm_edit_count": "25",
            "title_blacklist": "^blocked-title",
            "username_blacklist": "^badname",
            "spam_blacklist": r"evil\.example",
        },
    )
    assert response.status_code == 302
    config = SiteConfig.get_solo()
    assert config.site_name == "Governance Wiki"
    assert config.open_registration is False
    assert config.autoconfirm_age_days == 7
    assert config.autoconfirm_edit_count == 25
    assert config.title_blacklist == "^blocked-title"
    # DB blacklist applies immediately to the next write.
    with pytest.raises(Exception) as excinfo:
        create_page(title="Blocked-title page", main_content="x", author=user)
    assert getattr(excinfo.value, "code", "") == "title_blacklisted"
    # Invalid regex is rejected without saving.
    bad = client.post(
        "/special/site-config/",
        {
            "site_name": "Governance Wiki",
            "autoconfirm_age_days": "7",
            "autoconfirm_edit_count": "25",
            "title_blacklist": "([",
            "username_blacklist": "",
            "spam_blacklist": "",
        },
    )
    assert bad.status_code == 200
    assert SiteConfig.get_solo().title_blacklist == "^blocked-title"
    assert _client(_reader()).get("/special/site-config/").status_code == 403


def test_account_admin_create_delete_and_revoke_others_credentials(user):
    """Admins create/delete accounts and revoke others' credentials (item 2)."""
    client = _client(user)
    created = client.post(
        "/special/account-admin/",
        {
            "action": "create",
            "username": "made-by-admin",
            "password": "temporary-pass-1",
            "email": "made@example.org",
        },
    )
    assert created.status_code == 302
    target = WikiUser.objects.get(username="made-by-admin")
    assert target.groups.filter(name="user").exists()

    token, _key = create_api_token(user=target, label="cli", actor=target)
    target.groups.add(Group.objects.get(name="bot"))
    credential, _secret = create_bot_credential(user=target, actor=target, name="botty")
    session = UserSession.objects.create(
        session_key="gov-session-key",
        user=target,
        device="Test device",
        expires_at=timezone.now() + timedelta(days=1),
    )
    page = client.get("/special/account-admin/?user=made-by-admin")
    body = page.content.decode()
    assert page.status_code == 200
    assert "cli" in body and "botty" in body and "Test device" in body
    assert token.key not in body

    for payload in (
        {"action": "revoke_token", "username": target.username, "token_id": token.pk},
        {
            "action": "revoke_bot",
            "username": target.username,
            "credential_id": str(credential.credential_id),
        },
        {"action": "revoke_session", "username": target.username, "session_id": session.pk},
    ):
        assert client.post("/special/account-admin/", payload).status_code == 302
    token.refresh_from_db()
    credential.refresh_from_db()
    session.refresh_from_db()
    assert token.revoked_at is not None
    assert credential.revoked_at is not None
    assert session.revoked_at is not None
    assert ApiToken.objects.filter(pk=token.pk).exists()
    assert BotCredential.objects.filter(pk=credential.pk).exists()

    deleted = client.post(
        "/special/account-admin/",
        {"action": "delete", "username": target.username, "reason": "cleanup"},
    )
    assert deleted.status_code == 302
    target.refresh_from_db()
    assert target.is_deleted is True
    assert _client(_reader("gov-reader-2")).get("/special/account-admin/").status_code == 403


def test_manual_redirect_lifecycle_and_redirect_no(user):
    """Manual redirects create/retarget/remove; ?redirect=no shows source (item 3)."""
    make_page(title="Redirect Target", main="Target body", author=user)
    make_page(title="Other Target", main="Other body", author=user)
    client = _client(user)
    saved = client.post(
        "/special/redirects/",
        {"action": "save", "source_title": "Old Name", "target_title": "Redirect Target"},
    )
    assert saved.status_code == 302
    assert resolve_title("Old Name").page.primary_title == "Redirect Target"

    followed = client.get("/wiki/Old_Name")
    assert followed.status_code == 301
    source = client.get("/wiki/Old_Name?redirect=no")
    assert source.status_code == 200
    assert "This page is a redirect to" in source.content.decode()

    editor = client.get("/edit/Old_Name?redirect=no")
    assert editor.status_code == 200
    assert "#REDIRECT" in editor.content.decode()

    retargeted = client.post(
        "/special/redirects/",
        {"action": "save", "source_title": "Old Name", "target_title": "Other Target"},
    )
    assert retargeted.status_code == 302
    assert resolve_title("Old Name").page.primary_title == "Other Target"

    listing = client.get("/special/redirects/")
    assert "Old Name" in listing.content.decode()
    removed = client.post("/special/redirects/", {"action": "remove", "source_title": "Old Name"})
    assert removed.status_code == 302
    assert resolve_title("Old Name").page.primary_title == "Old Name"
    assert resolve_title("Old Name").is_redirect is False


def test_additional_slots_visible_editable_removable(user):
    """Extra slots show in the UI and can be added/edited/removed (item 4)."""
    page = make_page(title="Slot Page", main="Body", author=user)
    assert page.current_revision_id is not None
    edit_page(
        page_id=page.pk,
        author=user,
        base_revid=page.current_revision_id,
        additional_slots={"sidebar": ("text", "side notes")},
    )
    page.refresh_from_db()
    client = _client(user)
    body = client.get("/slots/Slot_Page").content.decode()
    assert "sidebar" in body and "side notes" in body and "main" in body

    saved = client.post(
        "/slots/Slot_Page",
        {
            "action": "save",
            "role": "data",
            "content_model": "json",
            "value": '{"answer": 42}',
            "base_revid": page.current_revision_id,
            "comment": "add data slot",
        },
    )
    assert saved.status_code == 302
    page.refresh_from_db()
    assert "answer" in client.get("/slots/Slot_Page").content.decode()

    removed = client.post(
        "/slots/Slot_Page",
        {"action": "remove", "role": "sidebar", "base_revid": page.current_revision_id},
    )
    assert removed.status_code == 302
    assert "side notes" not in client.get("/slots/Slot_Page").content.decode()


def test_maintenance_actions_and_queue_status(user):
    """New maintenance actions run and Job/Outbox status renders (item 5)."""
    Job.objects.create(type="demo.job", status="failed", last_error="boom")
    OutboxEvent.objects.create(
        event_type="demo.event",
        aggregate_type="page",
        aggregate_id="1",
        payload="{}",
    )
    CheckUserEvent.objects.create(
        event="auth.login",
        username="old",
        timestamp=timezone.now() - timedelta(days=365),
    )
    client = _client(user)
    body = client.get("/special/maintenance/").content.decode()
    assert "Job and outbox status" in body
    assert "demo.job" in body and "demo.event" in body
    for slug in (
        "rebuild-search-index",
        "push-search-index",
        "purge-checkuser",
        "notify-watchlist",
        "notify-protection-expiry",
        "sync-user-rights",
        "prune-sessions",
    ):
        assert slug in body
    checked = client.post("/special/maintenance/rebuild-search-index/", {"mode": "check"})
    assert checked.status_code == 200
    purged = client.post("/special/maintenance/purge-checkuser/", {"mode": "run", "confirm": "yes"})
    assert purged.status_code == 200
    assert not CheckUserEvent.objects.filter(username="old").exists()
    pushed = client.post(
        "/special/maintenance/push-search-index/", {"mode": "run", "confirm": "yes"}
    )
    assert pushed.status_code == 200
    assert "configured" in pushed.content.decode()


def test_revision_tags_move_swap_and_audits(user):
    """Post-hoc tags, move swap, binding/tag audits (item 7)."""
    first = make_page(title="Swap One", main="one", author=user)
    second = make_page(title="Swap Two", main="two", author=user)
    client = _client(user)
    swapped = client.post(
        "/move/Swap_One",
        {
            "new_title": "Swap Two",
            "reason": "swap test",
            "conflict_policy": "swap",
        },
    )
    assert swapped.status_code == 302
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.primary_title == "Swap Two"
    assert second.primary_title == "Swap One"

    ChangeTag.objects.create(name="gov-tag", display_name="Gov tag")
    revision_id = first.current_revision_id
    assert revision_id is not None
    tagged = client.post(f"/revision/{revision_id}/tags", {"action": "add", "tags": "gov-tag"})
    assert tagged.status_code == 302
    assert RevisionTag.objects.filter(revision_id=revision_id, tag__name="gov-tag").exists()
    audit = client.get("/special/tag-audit/?tag=gov-tag")
    assert "gov-tag" in audit.content.decode()
    untagged = client.post(f"/revision/{revision_id}/tags", {"action": "remove", "tags": "gov-tag"})
    assert untagged.status_code == 302
    assert not RevisionTag.objects.filter(revision_id=revision_id).exists()

    bindings = client.get("/special/binding-history/?kind=title&q=Swap")
    assert bindings.status_code == 200
    assert "released" in bindings.content.decode()
    categories = client.get("/special/binding-history/?kind=category")
    assert categories.status_code == 200


def test_checkuser_hide_version_plugins_and_visibility_flags(user):
    """CheckUser hide, plugin diagnostics, page/revision visibility (item 7)."""
    event = CheckUserEvent.objects.create(event="auth.login", username=user.username)
    client = _client(user)
    hidden = client.post(
        f"/special/checkuser/?mode=user&user={user.username}",
        {"action": "hide", "event_id": event.pk},
    )
    assert hidden.status_code == 302
    event.refresh_from_db()
    assert event.hidden is True

    version = client.get("/special/version/")
    assert "Installed extensions" in version.content.decode()
    assert "Hook contracts" in version.content.decode()
    reader_version = _client(_reader("gov-reader-3")).get("/special/version/")
    assert "Installed extensions" not in reader_version.content.decode()

    page = make_page(title="Visibility Page", main="secret body", author=user)
    revision_id = page.current_revision_id
    deleted = client.post(
        f"/revision/{revision_id}/deleted", {"deleted": "true", "next": "/recent-changes/"}
    )
    assert deleted.status_code == 302
    assert page.current_revision is not None
    page.current_revision.refresh_from_db()
    assert page.current_revision.deleted is True
    client.post(f"/revision/{revision_id}/deleted", {"deleted": "false"})

    suppressed = client.post(
        f"/suppress-page/{page.pk}", {"suppressed": "true", "next": "/recent-changes/"}
    )
    assert suppressed.status_code == 302
    page.refresh_from_db()
    assert page.is_suppressed is True
    assert _client(_reader("gov-reader-4")).get("/wiki/Visibility_Page").status_code == 404
    client.post(f"/suppress-page/{page.pk}", {"suppressed": "false"})
    page.refresh_from_db()
    assert page.is_suppressed is False


def test_og_image_from_representative_image(user):
    """Page head carries og:image from the representative image (item 7)."""
    from apps.file.services.files import upload_file
    from django.core.files.uploadedfile import SimpleUploadedFile

    upload_file(
        author=user,
        uploaded_file=SimpleUploadedFile("gov.png", b"\x89PNG\r\n\x1a\nfake", "image/png"),
        comment="og test",
    )
    make_page(
        title="Image Page",
        main="[[File:Gov.png]]\n\nBody",
        author=user,
        content_model="wikitext",
    )
    body = _client(user).get("/wiki/Image_Page").content.decode()
    assert 'property="og:image"' in body
