"""Regression tests for issue #29 (unwired features and broken experiences)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.utils import timezone

from apps.api.mediawiki.views import PARAMINFO_MODULES
from apps.core.services.qrcode_svg import qr_matrix, qr_svg
from apps.core.services.signatures import expand_signatures
from apps.echo.models import Notification
from apps.echo.services.notifications import notifications_for
from apps.special.services.catalog.system import version_context
from apps.special.services.listings import Param, param_choices
from apps.user.models import ApiToken, BotCredential
from apps.user.services.credentials import create_bot_credential, revoke_bot_credential
from apps.user.services.tokens import create_api_token, rotate_api_token
from apps.user.services.totp import provisioning_uri
from tests.factories import make_page, make_user

pytestmark = pytest.mark.django_db


def test_signature_tildes_expand_and_nowiki_is_left_alone(plain_user):
    """~~~~ becomes signature + timestamp; protected regions stay literal."""
    text = "Hi ~~~~ and ~~~ and ~~~~~ <nowiki>~~~~</nowiki> `~~~~` ~~~~~~"
    result = expand_signatures(text, plain_user)
    assert "[[User:bob|bob]]" in result
    assert "(UTC)" in result
    assert "<nowiki>~~~~</nowiki>" in result
    assert "`~~~~`" in result
    assert "~~~~~~" in result
    assert expand_signatures("~~~~", None) == "~~~~"


def test_qr_matrix_structure_and_svg():
    """The QR encoder produces finder patterns and a bounded SVG."""
    matrix = qr_matrix("otpauth://totp/Djanki:bob?secret=ABC&issuer=Djanki")
    size = len(matrix)
    assert size % 4 == 1
    assert matrix[0][:7] == [True] * 7
    assert matrix[6][8] is True  # timing
    assert "<svg" in qr_svg("HELLO")
    with pytest.raises(ValueError):
        qr_matrix("x" * 500)


def test_totp_label_encodes_issuer_and_account_separately():
    """Non-ASCII issuer/account are percent-encoded around a literal colon."""
    uri = provisioning_uri("SECRET", account_name="小柠: x", issuer="我的 Wiki")
    assert uri.startswith("otpauth://totp/%E6%88%91%E7%9A%84%20Wiki:")
    assert "%3A%20x?" in uri


def test_bot_credential_name_reuse_and_expired_status(plain_user):
    """A revoked bot name can be reused; expiry is not reported as revoked."""
    permission = Permission.objects.get(codename="bot")
    plain_user.user_permissions.add(permission)
    first, _secret = create_bot_credential(user=plain_user, actor=plain_user, name="worker")
    revoke_bot_credential(credential_id=first.credential_id, actor=plain_user)
    second, _secret = create_bot_credential(
        user=plain_user, actor=plain_user, name="worker", expires_at=None
    )
    assert second.name == "worker"
    assert second.expires_at is None
    assert BotCredential.objects.filter(user=plain_user).count() == 2
    expired = BotCredential.objects.create(
        user=plain_user,
        name="old",
        expires_at=timezone.now() - timedelta(days=1),
    )
    assert expired.status == "expired"
    assert second.status == "active"


def test_token_rotate_honours_chosen_lifetime(plain_user):
    """Rotating with days=7 gives the replacement a seven-day expiry."""
    token, _key = create_api_token(user=plain_user, label="cli", days=30, actor=plain_user)
    replacement, _key = rotate_api_token(token, days=7, actor=plain_user)
    delta = replacement.expires_at - timezone.now()
    assert timedelta(days=6) < delta <= timedelta(days=7)
    assert ApiToken.objects.get(pk=token.pk).status == "revoked"


def test_param_choices_derive_dropdowns():
    """Listing parameters get select choices by name; free text stays free."""
    assert param_choices(Param("namespace", "Namespace"))
    assert ("indefinite", "Indefinite") in param_choices(Param("expiry", "Expiry"))
    assert param_choices(Param("title", "Title")) == []


def test_paraminfo_covers_write_actions():
    """Paraminfo documents the nine previously missing write actions."""
    for module in (
        "watch",
        "options",
        "userrights",
        "block",
        "unblock",
        "patrol",
        "maniptags",
        "rollback",
        "thank",
    ):
        assert module in PARAMINFO_MODULES


def test_version_context_reports_backends_and_plugins():
    """Version context exposes backend kinds without secrets."""
    context = version_context()
    assert context["database"]
    assert "plugins" in context
    assert isinstance(context["parser_service"], bool)


def test_notifications_type_filter_and_open_marks_read(client, plain_user, user):
    """Type filtering narrows the list; opening a notification marks it read."""
    page = make_page(title="Watched", author=user)
    note = Notification.objects.create(
        recipient=plain_user,
        notification_type="watch",
        title="Watched changed",
        target_page=page,
        target_page_title="Watched",
    )
    Notification.objects.create(recipient=plain_user, notification_type="thanks", title="Thanks!")
    assert notifications_for(plain_user, notification_type="watch").count() == 1
    client.force_login(plain_user)
    response = client.get("/notifications/?type=thanks")
    assert b"Thanks!" in response.content
    assert b"Watched changed" not in response.content
    response = client.post("/notifications/", {"action": "open", "notification_id": note.pk})
    assert response.status_code == 302
    note.refresh_from_db()
    assert note.read_at is not None


def test_opensearch_descriptor(client):
    """The OpenSearch description document points at search and suggestions."""
    response = client.get("/opensearch.xml")
    assert response.status_code == 200
    assert b"OpenSearchDescription" in response.content
    assert b"searchTerms" in response.content


def test_patrol_toggle_unpatrols(client, user):
    """POSTing patrolled=false clears the patrolled flag."""
    page = make_page(title="Patrol Me", author=user)
    revision = page.current_revision
    assert revision is not None
    revision.patrolled = True
    revision.save(update_fields=["patrolled"])
    client.force_login(user)
    response = client.post(
        f"/patrol/{revision.pk}", {"patrolled": "false", "next": "/recent-changes/"}
    )
    assert response.status_code in (200, 302)
    revision.refresh_from_db()
    assert revision.patrolled is False


def test_history_offers_two_revision_compare(client, user):
    """History rows carry oldid/diff radios for a two-revision comparison."""
    make_page(title="History Page", author=user)
    client.force_login(user)
    response = client.get("/history/History Page")
    assert response.status_code == 200
    assert b'name="oldid"' in response.content
    assert b'name="diff"' in response.content


def test_gadgets_new_redirects_to_definition_editor(client, user):
    """?new=<name> jumps to the gadget definition page editor."""
    client.force_login(user)
    response = client.get("/special/gadgets/?new=MyGadget")
    assert response.status_code == 302
    assert "Gadget-MyGadget" in response["Location"]


def test_checkuser_finds_deleted_account(client, user):
    """CheckUser resolves soft-deleted accounts and labels them."""
    target = make_user(username="gone-user")
    target.is_deleted = True
    target.save(update_fields=["is_deleted"])
    client.force_login(user)
    response = client.get("/special/checkuser/?mode=user&user=gone-user")
    assert response.status_code == 200
    assert b"gone-user" in response.content
    assert b"deleted account" in response.content


def test_all_messages_language_switch(client, user):
    """AllMessages honours ?lang= and renders the language selector."""
    client.force_login(user)
    response = client.get("/special/all-messages/?lang=zh-hans")
    assert response.status_code == 200
    assert b'name="lang"' in response.content
    assert b"zh-hans" in response.content


def test_register_sends_confirmation_email(client, settings):
    """Registering with an email sends a confirmation message."""
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    response = client.post(
        "/register/",
        {
            "username": "newcomer",
            "email": "newcomer@example.com",
            "password": "a-long-enough-password-1",
        },
    )
    assert response.status_code in (200, 302)
    assert mail.outbox
    assert any(
        "confirm" in message.subject.lower() or "confirm" in message.body.lower()
        for message in mail.outbox
    )


def test_user_rights_updates_retained_group_expiry(client, user):
    """Re-applying rights with an expiry updates an already-held group."""
    target = make_user(username="rights-target")
    group, _created = Group.objects.get_or_create(name="sysop")
    target.groups.add(group)
    client.force_login(user)
    expiry = (timezone.now() + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M")
    response = client.post(
        f"/special/user-rights/?user={target.username}",
        {
            "user": target.username,
            "groups": ["sysop"],
            "expires": expiry,
            "apply_expiry_to_retained": "on",
            "reason": "extend",
        },
    )
    assert response.status_code in (200, 302)
    from apps.user.models import GroupGrant

    grant = GroupGrant.objects.filter(user=target, group=group).order_by("-pk").first()
    assert grant is not None
    assert grant.expires_at is not None


def test_search_multi_namespace_and_suggestions_filter(client, user):
    """Search accepts repeated namespace params without error."""
    make_page(title="Alpha Topic", main="alpha body", author=user)
    client.force_login(user)
    response = client.get("/search/?q=alpha&namespace=0&namespace=1")
    assert response.status_code == 200
    assert b'name="namespace"' in response.content


def test_listing_namespace_param_is_a_select(client, user):
    """A listing with a namespace parameter renders a dropdown."""
    client.force_login(user)
    response = client.get("/special/all-pages/")
    assert response.status_code == 200
    assert b'<select class="select" id="param-namespace"' in response.content


def test_version_page_shows_plugins_section(client, user):
    """The version page lists backend status and plugins."""
    client.force_login(user)
    response = client.get("/special/version/")
    assert response.status_code == 200
    assert b"Database" in response.content
    assert b"Plugins" in response.content


def test_api_help_documents_auth_and_inprop(client, user):
    """ApiHelp shows the Authorization header and correct inprop label."""
    client.force_login(user)
    response = client.get("/special/api-help/")
    assert response.status_code == 200
    assert b"Authorization: Token" in response.content
    assert b"Info properties (inprop)" in response.content
    assert b"Image info properties" not in response.content
